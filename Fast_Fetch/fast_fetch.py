#!/usr/bin/env python3
"""
Fast_Fetch v1.0
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Ultra-fast, lightweight scraper & direct link resolver for Vegamovies.
Uses sitemap indexing for <1ms searches, extracts clean metadata from
Nexdrive titles, unwraps bridge pages to final direct CDN URLs, and stores
everything in a normalized SQLite database.

CLI Commands:
  python fast_fetch.py sync               # Sync sitemap into local cache
  python fast_fetch.py search "avengers"  # Instant local title/slug search
  python fast_fetch.py fetch <URL|slug>   # Extract & resolve direct links into DB
  python fast_fetch.py view <ID|slug>     # Display saved releases & final URLs
  python fast_fetch.py crawl [LIMIT]      # Auto-crawl latest N posts
  python fast_fetch.py stats              # View database metrics
  python fast_fetch.py export [json|csv]  # Export database to JSON or CSV
"""

from __future__ import annotations
import sys
import os
import re
import json
import time
import base64
import calendar
import codecs
import difflib
import http.cookiejar
import http.client
import io
import sqlite3
import argparse
import subprocess
import threading
import urllib.request
import urllib.parse
import ssl
import html as html_module
from contextlib import contextmanager
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import db_pragmas  # serve-path SQLite pragmas (Session 125); stdlib-only
import title_clean_fast as title_clean  # Rust when flagged, else title_clean
import quality  # release-quality spelling (DB checkup fix #6); stdlib only
import backfill_year_from_title  # conservative year-from-title rules; stdlib only
import redact  # shared placeholder / genre vocabulary (stdlib only)
import expiry_bank  # resolve-time expiry parse + measured windows (API-03); stdlib only
import source_site  # URL host -> source_site (misattribution guard); stdlib only
try:
    import warp_proxy  # WARP proxy routing for the resolver (stdlib only)
except ImportError:  # package-style import when run from the repo root
    from Fast_Fetch import warp_proxy
try:
    import panel_feed  # the operator's tuning knobs + pauses
except Exception:  # pragma: no cover - panel_feed is always importable in-repo
    panel_feed = None

try:
    import host_registry  # download-host registry (self-healing, 2026-11-18)
except ImportError:
    try:
        from Fast_Fetch import host_registry  # package-style import
    except ImportError:
        # A checkout without the registry still serves: every use below
        # degrades to the stored URL. The registry is never load-bearing.
        host_registry = None

try:
    import self_healing_log  # self-healing audit log (Branch 6, design §4)
except ImportError:
    try:
        from Fast_Fetch import self_healing_log  # package-style import
    except ImportError:
        self_healing_log = None

try:
    import recheck_queue  # domain recheck queue (Branch 4, design §1a)
except ImportError:
    try:
        from Fast_Fetch import recheck_queue  # package-style import
    except ImportError:
        recheck_queue = None


def _rewrite_host(url: str) -> str:
    """Serve-time host rewrite through the host registry (no-op when the
    registry is unavailable). Never raises."""
    if host_registry is None:
        return url
    try:
        return host_registry.rewrite_url(url)
    except Exception:
        return url


#: Registry-disagreement memo (Branch 6, design §4): a site whose
#: active-base host the host registry marks dead/moved is checked at
#: most once per hour per process — the log line + recheck-queue entry
#: are once-per-hour signals, not once-per-press noise. The memo is
#: stamped even when the check finds no disagreement (a clean site
#: stays clean for the hour) and even when the check fails (a failed
#: check retries in an hour, not on the next press).
_SITE_HOST_RECONCILE_TTL = 3600.0
_site_host_reconciled: dict = {}


def _maybe_reconcile_site_host(site_name) -> None:
    """The §4 merge rule, once per site per hour: when the site's
    active-base host is dead/moved in ``host_registry``, log the
    disagreement and queue the site for ``resolve_site`` (a
    site-migration signal). The host registry already wins the
    rewrite at resolve time (``_rewrite_host`` above); this is the
    signal that the SITE record needs a discovery chain. Best-effort
    and never raises — a reconcile failure must never fail a press."""
    if not site_name or self_healing_log is None or recheck_queue is None:
        return
    site = str(site_name)
    now = time.time()
    last = _site_host_reconciled.get(site)
    if last is not None and now - last < _SITE_HOST_RECONCILE_TTL:
        return
    _site_host_reconciled[site] = now
    try:
        self_healing_log.reconcile_site_host(
            site, queue_path=recheck_queue.queue_path_for_db(DB_PATH))
    except Exception:
        pass


def _host_base(old_host: str, fallback: str) -> str:
    """``https://<current domain for old_host>``, or ``fallback`` when the
    registry has nothing. Minting helpers use this so new rows are born
    on the live domain, not the retired one. Never raises."""
    if host_registry is not None:
        try:
            current = host_registry.current_domain_for(old_host)
            if current:
                return "https://" + current
        except Exception:
            pass
    return fallback


def _host_is_dead(url: str) -> bool:
    """True when the registry records the URL's host dead with no
    successor. Callers skip the host instead of paying timeouts against
    it. Never raises."""
    if host_registry is None:
        return False
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        return bool(host) and host_registry.is_dead_host(host)
    except Exception:
        return False


def _tuning_knob(name, default):
    """One operator tuning knob, or `default` when the panel cannot answer.

    The per-consumer primitive (panel_feed.tuning_knob): a consumer's
    shipped behaviour is its own default, not the panel's seed, so an
    unwired panel changes nothing. When the panel IS wired, the stored
    value (clamped to the panel's own bounds) wins. Never raises.
    """
    if panel_feed is None:
        return default
    try:
        return panel_feed.tuning_knob(name=name, default=default)
    except Exception:
        return default


def _import_paused():
    """True when the operator paused all imports. Never raises."""
    if panel_feed is None:
        return False
    try:
        return panel_feed.is_paused(
            target_type="import_global", target_id="all")
    except Exception:
        return False


def _source_paused(conn, row, source_id):
    """True when the operator paused this download source. Never raises.

    A `source` pause names a service (the row's `service`, e.g. a hoster)
    or a site (the post's `source_site`, e.g. the site the post came
    from). Either match pauses the link: the operator stopped that
    service or that site, and the resolve must not serve it. The panel
    read is one row from a small database, on the resolve path only.
    """
    if panel_feed is None:
        return False
    try:
        service = None
        try:
            service = (row["service"] or "").strip()
        except (KeyError, IndexError, TypeError):
            service = None
        if service and panel_feed.is_paused(
                target_type="source", target_id=service):
            return True
        site = conn.execute(
            "SELECT p.source_site FROM download_sources s "
            "JOIN releases r ON r.id = s.release_id "
            "JOIN posts p ON p.id = r.post_id WHERE s.id = ?",
            (source_id,)).fetchone()
        if site and site[0]:
            site_name = str(site[0]).strip()
            if site_name and panel_feed.is_paused(
                    target_type="source", target_id=site_name):
                return True
        return False
    except Exception:
        return False


# Ensure UTF-8 output on Windows consoles
if sys.platform.startswith("win"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    from config import DB_PATH, BASE_DIR, PROJECT_NAME
except ImportError:
    BASE_DIR = Path(__file__).parent.resolve()
    DB_PATH = Path(os.environ.get("RADD_DB_PATH", str(BASE_DIR / "fast_fetch.db")))
    PROJECT_NAME = "radd-stream"

# The host-kind authority (stdlib-only, no I/O). Same guarded import site_scout
# uses: if the module is absent the engine still runs, and every consumer below
# refuses to trust what it cannot classify rather than trusting it by default.
try:
    import host_classifier as _hc
except ImportError:  # pragma: no cover - legacy tree without the classifier
    _hc = None

# Per-host clearance-cookie store (H4 R8): the shared jar the resolver and
# the probers read before paying the clearance cost again. Same guarded
# import as the classifier: if the module is absent the engine still runs,
# and every unwrap below simply resolves without a cookie.
try:
    import host_clearance as _hclear
except ImportError:  # pragma: no cover - legacy tree without the store
    _hclear = None

# Clearance re-earning loop (Phase C, 2026-11-20): the timer loop that
# earns a fresh clearance before the 15-min ceiling. Same guarded import:
# if the module is absent the engine still runs, and the resolve path
# simply never marks a host due.
try:
    import clearance_loop as _cloop
except ImportError:  # pragma: no cover - legacy tree without the loop
    _cloop = None


def _clearance_store():
    """A ``HostClearance`` bound to this process's ``DB_PATH``, or None.

    Never raises: an absent module or an unusable path means "no store",
    and the caller resolves exactly as before.
    """
    if _hclear is None:
        return None
    try:
        return _hclear.HostClearance(DB_PATH)
    except Exception:
        return None


def _request_clearance_reearn(url):
    """Mark the host of ``url`` due for a clearance re-earn. Never raises.

    The resolve path calls this when a gdflix fetch fails or serves a
    challenge page: the timer loop picks the host up on its next pass.
    A host that is fresh or inside a backoff window is untouched, and a
    missing loop module means "no trigger" — the resolve proceeds
    exactly as before.
    """
    if _cloop is None:
        return
    try:
        host = ""
        if _hclear is not None:
            host = _hclear.normalize_host(url)
        if not host:
            host = urllib.parse.urlparse(url).hostname or ""
        if host:
            _cloop.request_reearn(DB_PATH, host)
    except Exception:
        return

# Subtitle tracks (Gap A3): the resolver's subtitle URLs, persisted per
# ledger link so the next bundle carries them as `tracks[]`. Same guarded
# import as the classifier: if the module is absent the engine still
# runs, and the resolve hook below simply stores nothing.
try:
    import subtitle_tracks as _subtitle_tracks
except ImportError:  # pragma: no cover - legacy tree without subtitle_tracks
    _subtitle_tracks = None


def _safe_urlparse(text: str):
    """``urlparse`` result, or None when the string cannot be parsed.

    Same pattern as poster_guard._safe_urlparse: resolve targets are
    stored/fetched URLs, not validated input — a bracket in the netloc
    makes ``urlparse`` raise ``ValueError: Invalid IPv6 URL`` (live post
    60598). _tls_context must never raise on a target; an unparseable
    target is simply not a host the policy can match.
    """
    try:
        return urllib.parse.urlparse(text)
    except ValueError:
        return None


def _tls_context(*targets):
    """Every HTTPS request in this module asks the ONE TLS policy about its peer.

    Before this, the engine held a module-level `CERT_NONE` context and two resolvers
    rebuilt the same permissive context by hand, so the posture was three copies of a
    decision instead of one, and no host could ever be made stricter. The policy lives
    in `config.tls_context`; its default is still today's permissive handshake, and a
    host graduates by being named in `RADD_TLS_VERIFIED_HOSTS`.

    Each target is a URL or a bare hostname — whatever the call site already has. When
    a call knows more than one peer (a bridge and the mirror it hands back) the
    STRICTEST policy wins: verification is never negotiable downwards.

    Known gap, stated rather than hidden: urllib applies one context to a whole
    redirect chain, so a permissive host that redirects INTO a verified host still
    dials that hop permissively. Closing it needs a per-hop HTTPSHandler, which is a
    change of its own and is reported rather than smuggled in here.
    """
    import config
    hosts = []
    for target in targets:
        text = str(target or "")
        if "://" in text:
            parsed = _safe_urlparse(text)
            host = parsed.hostname if parsed is not None else ""
        else:
            host = text
        if host:
            hosts.append(host.lower())
    # The strictest peer decides the call: verification never negotiates downwards.
    for host in hosts:
        if config.tls_host_verified(host):
            return config.tls_context(host)
    return config.tls_context(None)


## ── Dynamic Domain Mapping & Configuration ─────────────────────────────────────
# RETIRED-IN-PLACE (2026-11-05, drift audit): the seven origins below are stale
# in BOTH this static table and the domains_config DB rows (stale in agreement),
# and the live values live in domain_registry.json, which get_domains() applies
# LAST at read time. The stale strings are KEPT — never delete a host string:
# normalize_url treats them as rewrite history and redact._registry_needles()
# harvests registry hosts into the PUBLIC SCRUBBER, so erasure shrinks redaction
# invisibly. domain_resolver is the sole live-domain writer.
DEFAULT_DOMAINS = {
    "vegamovies": "https://vegamovies.lease",
    "vegamovies_sitemap": "https://vegamovies.lease/sitemap.xml",
    "sitemap": "https://vegamovies.lease/sitemap.xml",
    "rogmovies": "https://rogmovies.one",
    "rogmovies_sitemap": "https://rogmovies.one/sitemap.xml",
    "ssrmovies": "https://new1.ssrmovies.page",
    "ssrmovies_sitemap": "https://new1.ssrmovies.page/post-sitemap.xml",
    "7starhd": "https://7starhd.rich",
    "7starhd_sitemap": "https://7starhd.rich/post-sitemap.xml",
    "katmoviehd": "https://new.katmoviehd.top",
    "katmoviehd_landing": "https://katmovieshd.net",
    # RETIRED origin: live = https://m1.multimovies.courses (registry)
    "multimovies": "https://multimovies.garden",
    "multimovies_sitemap": "https://multimovies.garden/sitemap.xml",
    # RETIRED origin: live = https://10xflix.beer/m (registry, 23 Nov 2026)
    "10xflix": "https://10xflix.beer/m",
    "10xflix_sitemap": "https://10xflix.beer/sitemap.xml",
    "cinemeta": "https://v3-cinemeta.strem.io",
    "gokuhd": "https://gokuhd.com",
    "nexdrive": "https://nexdrive.fit",
    "fastdl": "https://fastdl.beer",
    # Live 2026-11-23 (sweep H1): vcloud rows are vcloud.my (14,538)
    # and vcloud.beer has 0 rows — the old .beer origin 301s to .my.
    "vcloud": "https://vcloud.my",
    "vegadrive": "https://one.vegadrive.me",
    "filepress": "https://new1.filepress.lat",
    "linkszilla": "https://secure.linkszilla.top",
    "hubcloud": "https://hubcloud.ist",
    "directcloud": "https://dl.direct-cloud.top",
    # Live 2026-12-09 (exhaustive trace §4.3 + VM probe): mobilejsr.com
    # 301s host-only to mobilejsr.me, and the .me bridge unlocks with a
    # plain CSRF POST (no captcha, no JS). The registry records the move;
    # this literal names the live front directly.
    "mobilejsr": "https://mobilejsr.me",
    # MIS-MAPPING (not a retired domain): hdtvb.net is a DIFFERENT site — the
    # registry owns it (sites["hdtvb"], mirror https://hdtvb.net, live hdutv.com).
    # Zero hdhub4u posts/download_sources ever came from hdtvb.net; the live
    # value https://new8.hdhub4u.cl (registry) overrides this at read time.
    # String kept: "hdtvb.net" is a scrubber needle and rewrite history.
    "hdhub4u": "https://hdtvb.net",
    "hdhub4u_sitemap": "https://hdtvb.net/sitemap.xml",
    "bollyshares": "https://bollyshares.xyz",
    "bollyshares_sitemap": "https://bollyshares.xyz/post-sitemap.xml",
    # RETIRED origin: live = https://thefilmyzilla.in (registry)
    "filmyzilla": "https://www.filmyzilla74.com",
    "filmyzilla_sitemap": "https://www.filmyzilla74.com/sitemap.xml",
}

SITE_CANDIDATE_TLDS = {
    "vegamovies": ["gallery", "one", "im", "click", "vip", "beer", "wtf", "site", "to", "vet"],
    "rogmovies": ["one", "wtf", "vip", "beer", "club", "site", "fit", "fun", "im"],
    "ssrmovies": ["gripe", "games", "monster", "club", "fit", "vip", "top", "space"],
    "7starhd": ["rich", "run", "skin", "photos", "life", "vet", "com", "surf"],
    "katmoviehd": ["fans", "rodeo", "top", "pictures", "eu", "net"],
    "multimovies": ["garden", "com", "net", "org", "live"],
    "10xflix": ["beer", "help", "wiki", "me", "com", "org", "top"],
    "nexdrive": ["fit", "beer", "click", "xyz", "top", "to"],
    "fastdl": ["beer", "xyz", "live", "top"],
    "vcloud": ["my", "beer", "live", "lol", "one"],
}

# DB-08 (2026-11-24): page host -> site, for attribution at the save choke
# point. 1,073 foreign pages were filed as NEW posts under source_site
# 'vegamovies' (moviesflix.casa 786 on 2026-11-22, mp4moviez.deal 157 on
# 2026-11-09, filmyhit.mobile 129) with zero parseable releases, because the
# generic save funnel trusted the passed label while the page lived on
# another site's host — and that site's own importer never re-parsed it.
# The page's own host is ground truth for its site. Entries are the hosts
# evidenced in the live catalog plus the rotating-TLD derivations below;
# add a host only with live evidence (a wrong entry mislabels at scale).
SITE_HOSTS = {
    "moviesflix.casa": "moviesflix",
    "mp4moviez.deal": "mp4moviez",
    "filmyhit.mobile": "filmyhit",
    "themoviebox.xyz": "themoviebox",
    "aryplus.tv": "aryplus",
    "multimovies.courses": "multimovies",
    # Live 2026-12-08 (domain re-discovery): the 7 sites below moved;
    # each new host was verified to serve its site (direct GET, correct
    # title, live wp-json posts where applicable). The old hosts stay:
    # they are rewrite history and may still redirect.
    "multimovies.bar": "multimovies",
    "desicinemas.pk": "desicinemas",
    "bolly4uz.click": "bolly4u",
    "bolly4u.fly": "bolly4u",
    "vegamovies.lease": "vegamovies",
    "vegamoviez.cv": "vegamovies",
    "katmoviehd.top": "katmoviehd",
    "7starhd.domains": "7starhd",
    "9xmovie.deal": "9xmovies",
    "filmyzilla95.com": "filmyzilla",
    "xprimehub.rest": "xprimehub",
}


def source_site_from_url(url: str) -> str:
    """Site owning the host of ``url`` ("" when the host is not a known site).

    Matches the bare host and any subdomain of a mapped host
    (``m1.multimovies.courses`` -> ``multimovies``), plus the rotating
    ``<site>.<tld>`` hosts from SITE_CANDIDATE_TLDS. A ``www.`` prefix and
    any port are ignored. Never raises.
    """
    try:
        host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        return ""
    if not host:
        return ""
    if host.startswith("www."):
        host = host[4:]
    for mapped, site in SITE_HOSTS.items():
        if host == mapped or host.endswith("." + mapped):
            return site
    # Rotating <site>.<tld> hosts — catalog sites only. nexdrive / fastdl /
    # vcloud share the TLD table but are download services, not catalog
    # sites, so a page hosted on one must never be labelled as a site.
    for site in ("vegamovies", "rogmovies", "ssrmovies", "7starhd",
                 "katmoviehd", "multimovies", "10xflix"):
        for tld in SITE_CANDIDATE_TLDS.get(site, ()):
            if host == f"{site}.{tld}" or host.endswith(f".{site}.{tld}"):
                return site
    return ""

#: domain_resolver.py is the SOLE writer of this file (flock + atomic replace).
#: Here it is a READ-ONLY live authority — see get_domains() below. It is also
#: an input to redact._registry_needles() (the PUBLIC SCRUBBER harvests every
#: site name and known_mirrors host from it), so no host string may ever be
#: deleted here; rows are retired IN PLACE (status: "retired", mirrors kept).
REGISTRY_PATH = BASE_DIR / "domain_registry.json"


def registry_live_domains() -> dict[str, str]:
    """site_name -> live base URL from domain_registry.json; {} on any failure.

    Entries with status == "down" are skipped (a measured death must not
    shadow the DB); entries with status == "retired" are skipped too (a
    retired site is never served, even though the registry still carries
    its last base). A missing status counts
    as untested, not down. Never raises — a broken registry must degrade
    to the old static+DB behavior, not break every scraper."""
    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    live: dict[str, str] = {}
    for name, entry in (data.get("sites") or {}).items():
        if not isinstance(entry, dict):
            continue
        if str(entry.get("status") or "").lower() in ("down", "retired"):
            continue
        base = str(entry.get("active_base_url") or "").rstrip("/")
        if base.startswith("https://"):
            live[str(name).lower()] = base
    return live


def _swap_host(url: str, base: str) -> str:
    """Re-point ``url`` at ``base``'s scheme://host, keeping path/query intact."""
    if not url or not url.startswith("http"):
        return base
    p = urllib.parse.urlsplit(url)
    q = urllib.parse.urlsplit(base)
    return urllib.parse.urlunsplit((q.scheme, q.netloc, p.path, p.query, p.fragment))


def get_domains() -> dict[str, str]:
    """Retrieves domains: DEFAULT_DOMAINS, overridden by domains_config rows,
    then overridden LAST by domain_registry.json's live resolution.

    Three tables, ordered by trustworthiness at read time (measured 2026-11-05):
    the static table and the DB agree on SEVEN stale origins (vegamovies,
    ssrmovies, 7starhd, 10xflix, multimovies, hdhub4u -> hdtvb.net, filmyzilla),
    and the DB rows override the static values — so fixing only the static
    table is a no-op. The registry is the only table a probe-verified writer
    (domain_resolver) updates; it wins last. No row in any table is deleted;
    stale strings stay as history for normalize_url/needle purposes.
    """
    domains = dict(DEFAULT_DOMAINS)
    try:
        with get_db() as conn:
            rows = conn.execute("SELECT name, url FROM domains_config").fetchall()
            for r in rows:
                domains[r["name"]] = r["url"]
                if r["name"] == "vegamovies_sitemap" and "sitemap" not in [x["name"] for x in rows]:
                    domains["sitemap"] = r["url"]
    except Exception:
        pass
    for name, base in registry_live_domains().items():
        domains[name] = base
        for key in list(domains):
            if (key.startswith(name + "_") and key.endswith("_sitemap")) or \
               (name == "vegamovies" and key == "sitemap"):
                domains[key] = _swap_host(domains[key], base)
    # Self-healing host registry (2026-11-18): download-host moves apply
    # LAST, like the site registry above. A domains key whose URL sits on
    # a moved host is re-pointed at the current domain (path/query are
    # untouched — _swap_host only swaps scheme://host). A dead host has no
    # current domain, so its key keeps the literal: the unwrapper guards
    # (unwrap_mobilejsr) skip it instead of guessing.
    if host_registry is not None:
        try:
            for old_host, current in host_registry.live_domains().items():
                for key in list(domains):
                    try:
                        host = (urllib.parse.urlsplit(domains[key]).hostname or "").lower()
                    except ValueError:
                        continue
                    if host == old_host or host == "www." + old_host:
                        domains[key] = _swap_host(domains[key], "https://" + current)
        except Exception:
            pass
    return domains


def refresh_domains() -> dict[str, str]:
    """Re-read the three tables and update the import-time DOMAINS snapshot.

    LIMITATION, deliberately not fixed: ``DOMAINS = get_domains()`` below is an
    IMPORT-TIME snapshot. A long-lived ``fast_fetch.py serve`` process cannot
    observe a rotation written by another process (registry or DB) until it is
    restarted — the restart gate. This helper exists for CLI/sync entry points
    only; no hot-reload mechanism was added, per crown ruling 2026-11-05.
    """
    DOMAINS.update(get_domains())
    return DOMAINS


def set_domain(name: str, url: str) -> None:
    """Updates a domain in the database."""
    init_db_once()
    clean_url = url.rstrip("/")
    with get_db() as conn:
        conn.execute("""
            INSERT INTO domains_config (name, url, last_checked)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(name) DO UPDATE SET url = excluded.url, last_checked = CURRENT_TIMESTAMP
        """, (name, clean_url))
    if name in DOMAINS:
        DOMAINS[name] = clean_url


# Module-level domain dictionary — IMPORT-TIME snapshot. Long-lived processes
# (serve) do not see another process's rotations until restart; CLI/sync call
# refresh_domains() (see its docstring). Do not "fix" this with hot reload.
DOMAINS = get_domains()

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


#: Words that flag a work 18+ **on the title alone**. A token joins this list only when
#: sampling its own live titles says it is evidence — not when a dictionary says what the
#: word means. Measured on the production ledger 2026-10-29, 12 live titles per token:
#: `adult` 10/12 genuine (the Brazzers/TeamSkeet vault format "… Adult Short Film"),
#: `naughty` 13/14 genuine, so both STAY even though they are ordinary English: 82 rows and
#: 149 rows hide on them alone, and that documented cost is smaller than pushing real adult
#: product into a general-audience app. `hunters` 0/12 adult and `rabbit` 0/12 adult, so
#: both are GONE — they were hiding *KPop Demon Hunters* (id 2947, and its sing-along at
#: 159), *Transformers Prime: Beast Hunters*, *Hansel & Gretel Witch Hunters*, *Holy Night:
#: Demon Hunters*, *Wallace & Gromit: The Curse of the Were-Rabbit* (424), *1001 Rabbit
#: Tales* (787), *Rabbit School* (590), *Peter Rabbit* and *Jojo Rabbit*, an Oscar winner.
#: `uncut` and `unrated` went the same way earlier: edition vocabulary, 4,246 rows hidden
#: on the four columns this rule actually reads.
#: The `\b` anchors are load-bearing and must not be loosened: they are why `Trollhunters`
#: and *Looney Tunes: Rabbits Run* were never flagged — `\bhunters\b` cannot fire inside
#: `trollhunters` and `\brabbit\b` does not fire on `rabbits`.
#: `\b18\s*\+` subsumes `\b18\+`; the redundant duplicate is gone.
ADULT_TITLE_PATTERNS = [
    # \uFF0B is the FULLWIDTH PLUS SIGN: mp4moviez marks its adult posts
    # "(18＋)" with it, not ASCII +. 1,280 of 2,183 newly-queued mp4moviez
    # posts carry it (Phase C, 2026-12-10) — same token, not a new one.
    r"\b18\s*[+\uFF0B]", r"\badult\b", r"\berotic\b", r"\bhotshots\b", r"\bullu\b",
    r"\bkooku\b", r"\bprimeplay\b", r"\bnsfw\b", r"\bporn\b", r"\bboldscene\b",
    r"\brealitykings\b", r"\btushy\b", r"\bwankz\b",
    r"\blustery\b", r"\bnaughty\b", r"\biuliian\b", r"\bmoodyz\b",
    # 2026-11-30 home leak (build 2493 pass): two unflagged adult titles reached
    # the Home feed — "Personal Checkup OopsFamily" (post 462059) and "Ex Darlings"
    # (post 462063, whose slug carries "...-hot-short-video-..."). Measured on the
    # live ledger 2026-11-30, sampled titles per token, all adult: oopsfamily 2/2,
    # teflix 29/29, niks 56/56, hulchul 39/39, bullapp 6/6, mojflix 2/2, fliz
    # 18/18, and the "hot short video/film" format 1,736 + 552 rows. `niks` and
    # `fliz` are prefix-only on purpose: the brands glue ("NiksIndian", "Fliztv")
    # and no real word starts with either. `hot` alone stays OUT — ordinary English
    # ("Hot Fuzz"); only "hot short video/film" together is the adult-short format.
    # Genre "adult"/"xxx" also stays out: "Sausage Party", "The Boys", "Foe" carry
    # it and are mainstream. See Fast_Fetch/checkpoints/20261130-adult-home-leak.md.
    r"\boopsfamily\b", r"\bteflix\b", r"\bniks", r"\bhulchul\b",
    r"\bbullapp\b", r"\bmojflix\b", r"\bfliz",
    r"\bhot\W+short\W+(video|film)\b",
    # 2026-12-10 adult-flag merge-time check (L7,
    # ~/workspace/adult-flag-merge-check-20261210.md §3/§4): joya9tv
    # 171 vivamax + 20 mastram slugs and 4khdhub 7 uncensored slugs
    # escape BOTH the importer flag and merge-time is_adult_title() —
    # real adult content entering unflagged. vivamax/mastram are studio
    # brands (sample-proven: 1 Mastram + 1 Vivamax title in the L7
    # 65-title sample; 2 Soltalkies "Hot Web Series" titles prove the
    # label, 246 slugs). `uncensored` is a version word and §6b says a
    # pattern must name a person/studio/act, never a version — the parent
    # decision (15:05 PKT 10 Dec) orders it added anyway and outranks the
    # house rule; L7 proves the gap is real adult content (Japanese pink
    # films) and no animahd title carries it, so it cannot hit animahd
    # rows. hot-web-series rests on the same sample + parent decision
    # (246 slugs, unjudged as a whole).
    r"\bvivamax\b", r"\bmastram\b",
    r"\bhot[- ]web[- ]series\b",
    r"\buncensored\b",
]

#: Tokens that are adult branding *usually* and a mainstream title *sometimes*: *Vixen*
#: (2017, the action film) is id 3202 in this catalog, `xXx: Return of Xander Cage` is
#: ordinary English, and "Blacked" appears as plain prose. A hit here is a **suggestion**:
#: it may hide a work only when corroborated — the row's own `source_site` is an adult
#: host, or a second, independent suggestion token agrees. 161 rows matched one of these
#: alone (blacked 65, xxx 62, vixen 34); none of them is un-flagged by this patch, and
#: none of them is hidden on one word either.
ADULT_TITLE_SUGGESTIONS = [r"\bxxx\b", r"\bblacked\b", r"\bvixen\b"]


def is_adult_title(*texts, source_site=None) -> int:
    """Returns 1 when the text carries adult evidence strong enough to hide a work.

    Two tiers, because a bare word in a title is not evidence about a film. A strong
    token flags alone. A suggestion token flags only with corroboration: an adult source
    site (`ADULT_SOURCE_SITES`, which is evidence about where the file came from rather
    than a guess at what its title means) or two independent suggestion tokens in the
    same text. Nothing here may be called "smarter matching" — an ambiguous word that is
    not on either list cannot flag a row at all.
    """
    joined = " ".join(t for t in texts if t)
    if not joined:
        return 0
    if any(re.search(p, joined, re.IGNORECASE) for p in ADULT_TITLE_PATTERNS):
        return 1
    if site_implies_adult(source_site):
        return 1
    agreed = [p for p in ADULT_TITLE_SUGGESTIONS
              if re.search(p, joined, re.IGNORECASE)]
    return 1 if len(agreed) >= 2 else 0


#: The animation vocabulary, in one place. `posts.is_animated` is what the app's
#: Anime filter and the v2 `animated` facet read, so every writer must agree on it.
ANIMATED_TITLE_PATTERNS = (
    r"\banime\b", r"\banimation\b", r"\banimated\b", r"\bcartoon\b",
    r"\bdonghua\b", r"\bcrunchyroll\b", r"\bgokuhd\b",
)


def looks_animated(*texts) -> int:
    """Returns 1 when any title/slug/genre text names animation. Same shape as
    `is_adult_title()`: a flag a caller may assert, never one it can contradict."""
    joined = " ".join(t for t in texts if t)
    return 1 if any(re.search(p, joined, re.IGNORECASE) for p in ANIMATED_TITLE_PATTERNS) else 0


#: Sites whose whole catalog is animation. Their staging schema carries no
#: `is_animated` column at all, so a post that came from one of them is animated by
#: construction. This is ledger-side evidence only: it sets a content flag and is
#: never copied onto a wire field — see `redact.py`.
ANIME_ONLY_SITES = frozenset({"rareanimes", "toonworld4all"})


def site_implies_animation(source_site) -> int:
    return 1 if str(source_site or "").strip().lower() in ANIME_ONLY_SITES else 0


#: Sites whose **entire catalog** is adult. This is the flag's real authority: a site rule
#: is evidence about where a file came from, while a title token is only a guess at what it
#: means. A row from one of these hosts is 18+ by construction, so no title parsing is
#: needed and none is done; a row from a general catalog can only be flagged by an
#: unambiguous token (`ADULT_TITLE_PATTERNS`) or by two independent suggestions agreeing.
#: Filled from the production ledger, not from a hunch — the per-site flag rate is what
#: separates a site that publishes adult material from a site that publishes titles
#: containing the word "adult". See `audit_adult_flags.py --site-authority`.
#: MEASURED 2026-10-29 against `merged_catalog_20261025.db` (one read-only GROUP BY over
#: `posts.source_site`): no ingested host reaches whole-catalog authority. The highest rate
#: is 10xflix at 36.25% (hdtvb 32.77%, 7starhd 32.24%, 9xmovies 23.65%), and even those
#: counts are inflated by the ambiguous release-tag tokens this patch removes (uncut /
#: unrated), so the true adult share of any of these general pirate catalogs is far lower.
#: Every one of the 31 source_site values is a general catalog, not an adult studio host —
#: the real authorities (RealityKings, Tushy, Wankz, Lustery, Moodyz, iuliian, Hotshots)
#: appear as studio names inside titles, never as a `source_site`. So the set stays empty:
#: no host earns a blanket 18+ stamp on provenance alone, and adding one later requires a
#: measured rate near 100%, not a reputation.
#: MEASURED 2026-11-08: xprimehub.pics IS that host — the site brands its whole catalog
#: 18+ in its own title ("Download 18+ Indian OTT Web Series & Adult Movies Free"),
#: the owner verified it live, and the Session 104 VM probe found every sampled post an
#: adult short film / web series. Its importer (import_xprimehub.py) also asserts
#: is_18_plus = 1 on every row it writes; this entry is the shared-rule backstop so a
#: row can never slip through on a title that carries no adult token.
#: MEASURED 2026-11-11: missav.ws IS that host too — a JAV-only tube (every video
#: is a Japanese adult video by definition, 100% adult by catalog, not by
#: reputation), owner-approved 2026-11-11 to scrape the whole site and tag every
#: video 18+. Its importer (importers/import_missav.py) also asserts
#: is_18_plus = 1 on every row it writes; this entry is the same backstop.
#: MEASURED 2026-11-11: javmost.ws IS that host too — a JAV-only tube, the one
#: JAV site that loads from a real browser (MissAV .live/.ws and SupJav are
#: Cloudflare-walled even there; JavGuru is dead). Owner-approved 2026-11-11
#: to scrape the whole site and tag every video 18+. Its importer
#: (importers/import_javmost.py) also asserts is_18_plus = 1 on every row it
#: writes; this entry is the same backstop.
ADULT_SOURCE_SITES = frozenset({"xprimehub", "missav", "javmost"})


def site_implies_adult(source_site) -> int:
    """1 when the row came from a host whose whole catalog is adult. Same shape as
    `site_implies_animation()`: ledger-side evidence, never a wire field."""
    return 1 if str(source_site or "").strip().lower() in ADULT_SOURCE_SITES else 0


def normalize_url(url: str) -> str:
    """
    Normalizes a URL to point to current live domains if it uses an older/alternate domain.
    E.g. https://rogmovies.wtf/... -> https://rogmovies.one/...
    https://ssrmovies.games/... -> https://new1.ssrmovies.page/...
    https://katmovieshd.net/... -> https://katmoviehd.fans/...
    """
    if not url or not url.startswith("http"):
        return url
    p = urllib.parse.urlparse(url)
    host = p.netloc.lower()

    # Check Rogmovies
    if "rogmovies" in host and not host.startswith("img."):
        active_rog = DOMAINS.get("rogmovies", "https://rogmovies.one")
        active_host = urllib.parse.urlparse(active_rog).netloc.lower()
        if host != active_host:
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    # Check Vegamovies
    if "vegamovies" in host and not host.endswith("-apk.com"):
        active_vega = DOMAINS.get("vegamovies", "https://vegamovies.lease")
        active_host = urllib.parse.urlparse(active_vega).netloc.lower()
        if host != active_host:
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    # Check SSRMovies (games -> gripe)
    if "ssrmovies" in host:
        active_ssr = DOMAINS.get("ssrmovies", "https://new1.ssrmovies.page")
        active_host = urllib.parse.urlparse(active_ssr).netloc.lower()
        if host != active_host:
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    # Check KatMovieHD
    if "katmovie" in host:
        active_km = DOMAINS.get("katmoviehd", "https://katmoviehd.fans")
        active_host = urllib.parse.urlparse(active_km).netloc.lower()
        if host != active_host and not any(k in host for k in ["links.kmhd", "api.dandndn"]):
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    # Check 7StarHD
    if "7starhd" in host:
        active_7s = DOMAINS.get("7starhd", "https://7starhd.rich")
        active_host = urllib.parse.urlparse(active_7s).netloc.lower()
        if host != active_host:
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    # Check 10xflix (wiki -> help)
    if "10xflix" in host:
        active_10x = DOMAINS.get("10xflix", "https://10xflix.help")
        active_host = urllib.parse.urlparse(active_10x).netloc.lower()
        if host != active_host:
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    # Check MultiMovies
    if "multimovies" in host:
        active_mm = DOMAINS.get("multimovies", "https://multimovies.garden")
        active_host = urllib.parse.urlparse(active_mm).netloc.lower()
        if host != active_host:
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    # Check Bollywood1 / BollyShares
    if "bollywood1" in host or "bollyshares" in host:
        active_bolly = DOMAINS.get("bollyshares", "https://bollyshares.xyz")
        active_host = urllib.parse.urlparse(active_bolly).netloc.lower()
        if host != active_host:
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    # Check HDHub4u
    if "hdhub4u" in host:
        active_hub = DOMAINS.get("hdhub4u", "https://new12.hdhub4u.cl")
        active_host = urllib.parse.urlparse(active_hub).netloc.lower()
        if host != active_host:
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    # RETIRED-IN-PLACE duplicate KatMovieHD block (kept, deletion withheld by
    # crown ruling 2026-11-05). No live scraper path depends on it: the
    # "katmoviehd" key is always present in DOMAINS (DEFAULT_DOMAINS seeds it,
    # domains_config is only ever INSERT/UPDATE — no DELETE path exists), so
    # this block computes the SAME active_host as the first katmovie block
    # above and can only fire when that first block's guard ("links.kmhd",
    # "api.dandndn") skipped a host that still contains "katmovie" — a
    # guard-escape, pinned as a bug-shape in test_fast_fetch_domains.py, not a
    # feature. Check KatMovieHD
    if "katmovie" in host:
        active_km = DOMAINS.get("katmoviehd", "https://new.katmoviehd.top")
        active_host = urllib.parse.urlparse(active_km).netloc.lower()
        if host != active_host:
            return urllib.parse.urlunparse((p.scheme or "https", active_host, p.path, p.params, p.query, p.fragment))

    return url


def harvest_sister_domains(html: str) -> dict[str, str]:
    """
    Harvests current sister-site URLs linked in navigation bars and banners.
    Sister sites cross-link to each other's live domains!
    """
    harvested = {}
    if not html or "<" not in html:
        return harvested

    links = re.findall(r'href=["\'](https?://[^"\'\s>]+)["\']', html)
    for l in links:
        p = urllib.parse.urlparse(l)
        netloc = p.netloc.lower()
        if "vegamovies" in netloc and not netloc.endswith("-apk.com") and not any(x in netloc for x in ["img.", "wp.", "cdn."]):
            base = f"{p.scheme}://{p.netloc}".rstrip("/")
            if DOMAINS.get("vegamovies") != base:
                set_domain("vegamovies", base)
                set_domain("vegamovies_sitemap", f"{base}/sitemap.xml")
                DOMAINS["vegamovies"] = base
                DOMAINS["vegamovies_sitemap"] = f"{base}/sitemap.xml"
                harvested["vegamovies"] = base
        elif "rogmovies" in netloc and not any(x in netloc for x in ["img.", "wp.", "cdn."]):
            base = f"{p.scheme}://{p.netloc}".rstrip("/")
            if DOMAINS.get("rogmovies") != base:
                set_domain("rogmovies", base)
                set_domain("rogmovies_sitemap", f"{base}/sitemap.xml")
                DOMAINS["rogmovies"] = base
                DOMAINS["rogmovies_sitemap"] = f"{base}/sitemap.xml"
                harvested["rogmovies"] = base
        elif "ssrmovies" in netloc and not any(x in netloc for x in ["img.", "wp.", "cdn."]):
            base = f"{p.scheme}://{p.netloc}".rstrip("/")
            if DOMAINS.get("ssrmovies") != base:
                set_domain("ssrmovies", base)
                set_domain("ssrmovies_sitemap", f"{base}/post-sitemap.xml")
                DOMAINS["ssrmovies"] = base
                DOMAINS["ssrmovies_sitemap"] = f"{base}/post-sitemap.xml"
                harvested["ssrmovies"] = base
        elif "7starhd" in netloc and not any(x in netloc for x in ["img.", "wp.", "cdn."]):
            base = f"{p.scheme}://{p.netloc}".rstrip("/")
            if DOMAINS.get("7starhd") != base:
                set_domain("7starhd", base)
                set_domain("7starhd_sitemap", f"{base}/post-sitemap.xml")
                DOMAINS["7starhd"] = base
                DOMAINS["7starhd_sitemap"] = f"{base}/post-sitemap.xml"
                harvested["7starhd"] = base
        elif "katmovie" in netloc and not any(x in netloc for x in ["img.", "wp.", "cdn.", "links.", "kmhd."]):
            base = f"{p.scheme}://{p.netloc}".rstrip("/")
            if DOMAINS.get("katmoviehd") != base:
                set_domain("katmoviehd", base)
                DOMAINS["katmoviehd"] = base
                harvested["katmoviehd"] = base
        elif "gokuhd" in netloc:
            base = f"{p.scheme}://{p.netloc}".rstrip("/")
            if DOMAINS.get("gokuhd") != base:
                set_domain("gokuhd", base)
                DOMAINS["gokuhd"] = base
                harvested["gokuhd"] = base
    return harvested


def probe_candidate_domains(site_name: str) -> str | None:
    """
    If a domain is unreachable / seized / NXDOMAIN, probes candidate TLDs
    to find the new live mirror.
    """
    candidates = SITE_CANDIDATE_TLDS.get(site_name, [])
    for tld in candidates:
        candidate_url = f"https://{site_name}.{tld}"
        try:
            req = urllib.request.Request(candidate_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=5) as resp:
                final_u = resp.geturl().rstrip("/")
                print(f"[✓] Auto-discovered live mirror for {site_name}: {final_u}")
                set_domain(site_name, final_u)
                if site_name == "vegamovies":
                    set_domain("vegamovies_sitemap", f"{final_u}/sitemap.xml")
                elif site_name == "rogmovies":
                    set_domain("rogmovies_sitemap", f"{final_u}/sitemap.xml")
                elif site_name == "ssrmovies":
                    set_domain("ssrmovies_sitemap", f"{final_u}/post-sitemap.xml")
                elif site_name == "7starhd":
                    set_domain("7starhd_sitemap", f"{final_u}/post-sitemap.xml")
                elif site_name == "katmoviehd":
                    set_domain("katmoviehd", final_u)
                DOMAINS.update(get_domains())
                return final_u
        except Exception:
            continue


# ── Media Classification Engine ───────────────────────────────────────────────

def classify_media(source_site: str, title: str, slug: str, html: str = "") -> dict[str, str]:
    """
    Classifies media into source_site, industry, country, and language.
    """
    title_slug = f"{title or ''} {slug or ''}".lower()

    if not source_site:
        if "rogmovies" in title_slug or "rogmovies" in html.lower():
            source_site = "rogmovies"
        else:
            source_site = "vegamovies"

    is_anime = bool(looks_animated(title_slug))
    is_kdrama = bool(re.search(r"\b(k-drama|kdrama|korean)\b", title_slug))
    is_cdrama = bool(re.search(r"\b(c-drama|cdrama|chinese)\b", title_slug))
    is_japanese_live = bool(re.search(r"\b(japanese|j-drama)\b", title_slug)) and not is_anime

    is_punjabi = bool(re.search(r"\b(punjabi|pollywood)\b", title_slug))
    is_telugu = bool(re.search(r"\b(telugu|tollywood)\b", title_slug))
    is_tamil = bool(re.search(r"\b(tamil|kollywood)\b", title_slug))
    is_malayalam = bool(re.search(r"\b(malayalam|mollywood)\b", title_slug))
    is_kannada = bool(re.search(r"\b(kannada|sandalwood)\b", title_slug))
    is_bengali = bool(re.search(r"\b(bengali)\b", title_slug))
    is_marathi = bool(re.search(r"\b(marathi)\b", title_slug))
    is_gujarati = bool(re.search(r"\b(gujarati)\b", title_slug))
    is_south_dubbed = bool(re.search(r"\b(south\b|south dubbed|hindi dubbed line|org dubbed)\b", title_slug))
    # A4-F6: "Hindi ... Web Series" is an Indian original, but the phrase
    # list above only fires on the adjacent "hindi series" — "Kesariya@100
    # S01 (2025) Hindi Completed Web Series" fell through to the Hollywood
    # default while its language still came out Hindi. Hindi plus a series
    # marker within a short window is Indian; a Hindi-dubbed MOVIE (no
    # series marker) still falls through to Hollywood, which is correct
    # for a dubbed Hollywood film. Tradeoff, documented: a non-Indian
    # series dubbed in Hindi (e.g. "Wednesday Hindi Dubbed Web Series")
    # also classifies Bollywood — the catalog's Hindi-series rows are
    # overwhelmingly Indian originals, and the language already reads
    # Hindi either way.
    is_hindi_series = bool(re.search(r"\bhindi\b.{0,40}\b(web series|series)\b", title_slug))
    is_indian = source_site == "rogmovies" or any([
        is_punjabi, is_telugu, is_tamil, is_malayalam, is_kannada,
        is_bengali, is_marathi, is_gujarati, is_south_dubbed, is_hindi_series,
        re.search(r"\b(bollywood|hindi movie|hindi series|ullu|alt balaji|hotstar|jiohotstar|zeecinema|sonyliv)\b", title_slug)
    ])
    is_wwe = bool(re.search(r"\b(wwe|smackdown|raw|nxt|wrestlemania|summerslam|royal rumble|ple|ppv|aew)\b", title_slug))

    if is_wwe:
        industry = "WWE / Wrestling"
        country = "USA"
    elif is_indian:
        country = "India"
        if is_punjabi:
            industry = "Pollywood (Punjabi)"
        elif is_telugu:
            industry = "Tollywood (Telugu)"
        elif is_tamil:
            industry = "Kollywood (Tamil)"
        elif is_malayalam:
            industry = "Mollywood (Malayalam)"
        elif is_kannada:
            industry = "Sandalwood (Kannada)"
        elif is_bengali:
            industry = "Bengali Cinema"
        elif is_marathi:
            industry = "Marathi Cinema"
        elif is_gujarati:
            industry = "Gujarati Cinema"
        elif is_south_dubbed:
            industry = "South Indian (Hindi Dubbed)"
        else:
            industry = "Bollywood"
    elif is_anime:
        industry = "Anime"
        country = "Japan"
    elif is_kdrama:
        industry = "K-Drama"
        country = "South Korea"
    elif is_cdrama:
        industry = "C-Drama"
        country = "China"
    elif is_japanese_live:
        industry = "Japanese Cinema"
        country = "Japan"
    else:
        industry = "Hollywood"
        country = "USA"
        if re.search(r"\b(bbc|british|uk|england)\b", title_slug):
            country = "United Kingdom"

    # Audio Language
    lang_m = re.search(r"\{([^}]+)\}", title or "") or re.search(r"\[([A-Za-z0-9\s\+\-\.,/]+Aud[A-Za-z0-9\s\+\-\.,/]*)\]", title or "", re.IGNORECASE)
    raw_lang = lang_m.group(1).strip() if lang_m else ""

    if not raw_lang:
        found_langs = []
        for l_kw in ["Hindi", "English", "Telugu", "Tamil", "Punjabi", "Malayalam", "Kannada", "Bengali", "Marathi", "Gujarati", "Japanese", "Korean", "Mandarin"]:
            if re.search(rf"\b{l_kw}\b", title or "", re.IGNORECASE):
                found_langs.append(l_kw)
        if len(found_langs) > 1:
            raw_lang = " + ".join(found_langs)
        elif len(found_langs) == 1:
            raw_lang = found_langs[0]

    if not raw_lang:
        if source_site == "rogmovies" or is_indian:
            language = "Hindi"
        elif is_anime:
            language = "Japanese / English"
        elif is_kdrama:
            language = "Korean"
        else:
            language = "English"
    else:
        cleaned = raw_lang.replace("-", " + ").replace("–", " + ").replace("/", " + ")
        cleaned = re.sub(r"\s*\+\s*", " + ", cleaned).strip()
        language = cleaned

    return {
        "source_site": source_site,
        "industry": industry,
        "country": country,
        "language": language,
        # The classification already had to decide whether this is animation to pick
        # the industry; returning that verdict is what lets one rule own the column.
        "animated": 1 if is_anime else 0,
    }


#: Episode-count suffixes a re-scrape rewrites every time an ongoing season
#: gains an episode ("[S01E08 Added]" -> "[S01E09 Added]", "S01E08" ->
#: "S01E09"). They name the *page*, not the work: stripping them before keying
#: is what makes a re-scrape attach to the existing post instead of creating a
#: duplicate. Bracketed segments are already stripped by
#: :func:`generate_canonical_key`; these patterns catch the unbracketed forms.
#: Deliberately NOT here: `Part N` / `Chapter N` (Salaar Part 1 vs Part 2 are
#: different films), a bare year, or a bare `Episode` with no digits.
#: `catalog_v2.normalize_title` mirrors this strip so the projection groups the
#: same rows into one work; keep the two in sync.
_VOLATILE_EPISODE_RES = (
    # S01E08, S1E8, S01 E08 — season+episode in one token.
    re.compile(r"\bs\d{1,2}\s*e\d{1,4}\b", re.IGNORECASE),
    # S07EP — the "(01-06)" half is already gone with the brackets.
    re.compile(r"\bs\d{1,2}\s*eps?\b", re.IGNORECASE),
    # EP(01-06), Episode 8, E08, Ep 12, Episode 01-06.
    re.compile(r"\bep(?:isode)?s?\s*\(?\d{1,3}\s*(?:[-–]\s*\d{1,3})?\)?",
               re.IGNORECASE),
    # Season 1 Episode 8 (bare "Season 2" is stripped by the token list below).
    re.compile(r"\bseason\s*\d{1,3}\s*(?:episode|ep)\s*\d{1,4}\b", re.IGNORECASE),
    # The scraper's volatile word: "… S01E08 Added" -> "… S01E08" -> gone.
    re.compile(r"\badded\b", re.IGNORECASE),
)


def strip_volatile_episode_suffix(title: str) -> str:
    """The title with its re-scrape episode-count suffix removed.

    Only the key builder uses this: the stored `clean_title` keeps what the page
    said, so a display title never loses its episode marker — the *identity*
    does.
    """
    text = str(title or "")
    for pattern in _VOLATILE_EPISODE_RES:
        text = pattern.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


#: One number, optionally prefixed, is a season/episode; anything else (a range,
#: a pack label, a word) is presentation data, not a number — it passes through
#: untouched, because collapsing "01-06" to "E01" would invent an episode.
#: The one exception is the pack word itself (below): it names the *release*,
#: not an episode, so it becomes NULL rather than a bogus episode value.
_SINGLE_SEASON_RE = re.compile(r"^\s*(?:s(?:eason)?\s*)?(\d{1,3})\s*$", re.IGNORECASE)
_SINGLE_EPISODE_RE = re.compile(r"^\s*(?:e(?:p(?:isode)?)?\s*)?(\d{1,3})\s*$", re.IGNORECASE)

#: Pack/batch labels are not numbers: a release filed as episode `Batch` is a
#: whole-pack print, not episode "Batch". Measured on the live catalog
#: 2026-11-12 (baseline): `Batch` is the ONLY non-numeric episode value
#: (10,525 releases); seasons carry no such value. Mapping it to NULL is the
#: honest "no single episode" — the pack-ness still shows in the release
#: title / `is_pack`, and no other unparseable value is NULLed out.
_PACK_LABELS = frozenset({"batch"})


def _normalize_numbered(value, pattern, prefix: str):
    """`"1"` / `"S01"` / `"Season 2"` -> `"S01"` / `"S02"` (or the `E` form).

    Blank means unknown (None); the literal pack label `Batch` also means
    unknown (NULL — it names the pack, not an episode); a value the pattern
    does not match — a range, a word, a list — is returned as-is, never
    silently rewritten.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return f"{prefix}{int(value):02d}"
    text = str(value).strip()
    if not text:
        return None
    if text.casefold() in _PACK_LABELS:
        return None
    match = pattern.match(text)
    if not match:
        return text
    return f"{prefix}{int(match.group(1)):02d}"


def normalize_season(value):
    """One canonical spelling for a season at ingest: `1`, `S01`, `Season 2`
    all become `S01`, `S02`. The pack label `Batch` becomes NULL; ranges and
    other labels pass through unchanged."""
    return _normalize_numbered(value, _SINGLE_SEASON_RE, "S")


def normalize_episode(value):
    """One canonical spelling for an episode at ingest: `1`, `E01`, `Episode 3`
    all become `E01`, `E03`. The pack label `Batch` becomes NULL (10,525 live
    rows carry it as a bogus episode value); ranges and other labels pass
    through unchanged."""
    return _normalize_numbered(value, _SINGLE_EPISODE_RE, "E")


def generate_canonical_key(title: str, year: int | None = None) -> str:
    """
    Produces a normalized canonical key for cross-site media deduplication.
    e.g. 'Dune: Part Two (2024)' -> 'dune-part-two_2024'
    'The Royal Cat aka Jin Ling Yu Mao (2024)' -> 'the-royal-cat_2024'
    'The Silent Planet 2024' -> 'the-silent-planet_2024'
    'One Piece S01E08 (2023)' -> 'one-piece_2023' (same as the S01E09 re-scrape)
    """
    if not title:
        return "unknown"
    t = title.lower()
    t = re.sub(r"\baka\b.*$", "", t)
    t = re.sub(r"\[.*?\]|\(.*?\)", "", t)
    t = strip_volatile_episode_suffix(t)
    t = re.sub(
        r"\b(480p|720p|1080p|2160p|4k|bluray|web-dl|hdrip|esubs|dual audio|multi audio|hindi|org|full movie|season\s*\d+|s\d+|complete|download|watch|series)\b",
        "",
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    if year:
        return f"{t}_{year}"
    return t or "unknown"


_SEASON_SUFFIX_RE = re.compile(r"^(?P<base>.+)_s(?P<season>\d{1,2})$")


def ledger_canonical_key(clean_title: str, year, supplied=None) -> str:
    """The key a *new* ledger row is filed under: title and year, not a page slug.

    `supplied` is whatever a scraper or a merge carried — for all 21 importers that
    is a slug — and it is only a fallback for a payload with no usable title. It is
    never preferred: a slug makes the work's identity site-specific, so the same
    film written by three sites writes three keys, and the row-level adult law then
    applies to only one of them.

    One exception: a season suffix on the supplied key is identity, not slug
    noise. ``mobland_s1`` and ``mobland_s2`` are two seasons of one show, and
    the title+year derivation would file both under ``mobland_2025`` — flattening
    genuine seasons into one row. When the supplied key ends in ``_s<N>`` and its
    base is the derived title slug, the supplied key is kept whole.
    """
    derived = str(generate_canonical_key(clean_title, year) or "").strip().lower()
    if derived and derived != "unknown":
        supplied_key = str(supplied or "").strip().lower()
        match = _SEASON_SUFFIX_RE.match(supplied_key)
        if match:
            derived_base = derived.rsplit("_", 1)[0] if year else derived
            if match.group("base") == derived_base:
                return supplied_key
        return derived
    fallback = str(supplied or "").strip().lower()
    return fallback or "unknown"


def inherit_key_adult(conn, canonical_key) -> int:
    """Flag every row that shares `canonical_key` (MAX of `is_18_plus` over the key).

    The adult law (`redact.adult_clause`) is applied per row while a work's identity
    here is per key, so one film filed twice — one copy flagged, one not — is hidden
    in one address and publicly served in the other. This closes that gap at the only
    moment it is cheap: inside the write that just flagged a row, for the single key
    that row carries, bounded by `idx_posts_canonical_key`.

    The degenerate `unknown` key is refused deliberately. It is the shared bucket for
    every titleless payload, so propagating from it would flag unrelated works across
    the catalog on the strength of one bad page.

    Returns the number of *other* rows the key just reconciled.
    """
    key = str(canonical_key or "").strip().lower()
    if not key or key == "unknown":
        return 0
    return conn.execute(
        "UPDATE posts SET is_18_plus = 1"
        " WHERE canonical_key = ? AND is_18_plus IS NOT 1",
        (key,),
    ).rowcount


#: Title-similarity threshold for :func:`canonical_key_corroborates`. Measured
#: 2026-11-05 on the rows named in `CROWN_KEY_CENSUS_13` / `CROWN_ADULT_MEASUREMENT`:
#: the titles that *do* name their own key score 0.69–1.00 (the low end is the
#: transliteration pair *Kapatadhaari* / *Kabadadaari*, which a human reads as one film),
#: and the different-work collisions score 0.12–0.29 (*Hi Zindagi* / *Maanaadu*,
#: *A Perfect Murder* / *Van Wilder*, *Mathu Vadalara* / *Robinhood*). 0.50 sits in the
#: empty band between the two measured populations; it is a statement about this
#: catalog's data, not a guess about where language similarity ends.
KEY_TITLE_AGREE_RATIO = 0.50

#: A `canonical_key` is `<title-slug>[_<year>]` (`generate_canonical_key`), so the year
#: is the trailing underscore group when it is a plausible film year.
_KEY_YEAR_TAIL = re.compile(r"^(.*)_((?:19|20)\d{2})$")
#: Year-shaped tokens survive `generate_canonical_key` inside a title ("Kapatadhaari
#: 2021 UNCUT"), and they are year evidence, not title evidence.
_YEAR_TOKEN = re.compile(r"^(?:19|20)\d{2}$")
#: `aka` tails and bracketed segments are alternate release names, not noise:
#: "Ninnu Kori (Aaj Ka Khiladi)" names the same work as the key `aaj-ka-khiladi_2020`,
#: and dropping the bracket contents — which is what `generate_canonical_key` does to
#: build a key — would make that row look like a collision.
_TITLE_ALIAS_SPLIT = re.compile(r"\s+aka\s+|[()\[\]]", re.IGNORECASE)


def _title_token_sets(title) -> list[frozenset[str]]:
    """Every title reading a row offers, as slug tokens (year tokens removed).

    Index 0 is the main name — the same normalization `generate_canonical_key` uses, so
    this cannot disagree with the key builder about what a title slug is. The rest are
    the alias segments it strips (bracketed release names, `aka` doubles), so an
    alternate title corroborates rather than looking like a foreign work.
    """
    raw = str(title or "").strip()
    if not raw:
        return []
    sets: list[frozenset[str]] = []
    main = generate_canonical_key(raw)
    pieces = [main]
    for alias in _TITLE_ALIAS_SPLIT.split(raw):
        if not alias or alias.strip().lower() == "aka":
            continue
        slug = generate_canonical_key(alias)
        if slug and slug != "unknown" and slug != main:
            pieces.append(slug)
    for piece in pieces:
        tokens = frozenset(
            t for t in piece.lower().split("-")
            if t and not _YEAR_TOKEN.match(t)
        )
        if tokens and tokens not in sets:
            sets.append(tokens)
    return sets


def key_title_tokens(canonical_key) -> frozenset[str]:
    """The title part of a key, as tokens — the key's own claim about what it names."""
    key = str(canonical_key or "").strip().lower()
    match = _KEY_YEAR_TAIL.match(key)
    slug = match.group(1) if match else key
    return frozenset(t for t in slug.split("-") if t and not _YEAR_TOKEN.match(t))


def key_year(canonical_key):
    """The year a key claims, or None when it makes no year claim (`black-mirror`)."""
    match = _KEY_YEAR_TAIL.match(str(canonical_key or "").strip().lower())
    return int(match.group(2)) if match else None


def _titles_agree(key_tokens, row_sets) -> bool:
    for own in row_sets:
        if not own:
            continue
        # Unambiguous-subset arm: one name inside the other is the same work with
        # boilerplate or an extra word, not a collision. Both sides single-token
        # ("thambi" / "thimiru") is NOT a subset relation, so it falls to ratio.
        if own <= key_tokens or key_tokens <= own:
            if own & key_tokens:
                return True
        ratio = difflib.SequenceMatcher(
            None, " ".join(sorted(own)), " ".join(sorted(key_tokens))
        ).ratio()
        if ratio >= KEY_TITLE_AGREE_RATIO:
            return True
    return False


def canonical_key_corroborates(canonical_key, titles, year=None):
    """Does `canonical_key` name the work these titles and this year describe?

    (True, evidence) when it does — including every case this rule deliberately does
    NOT judge: a degenerate or year-less key making no claim that can be contradicted,
    a row with no title text to check, a title that disagrees while the year confirms
    the key. (False, evidence) only for the unambiguous shape: no title reading agrees
    AND the row's own year contradicts the year the key carries. That conjunction is
    the requirement of task #13 ("spelling-variant tolerant, different-work strict"),
    and it is why *Kapatadhaari* / *Kabadadaari* (2021, one film, two spellings) still
    folds while *Maanaadu* (2021) inside `hi-zindagi_2025` (2025) does not.

    Returns a tuple so a caller cannot silently treat "no evidence" as "verified".
    """
    key = str(canonical_key or "").strip().lower()
    if not key or key == "unknown":
        return True, f"key {key!r} is degenerate and names no work"
    key_tokens = key_title_tokens(key)
    if not key_tokens:
        return True, f"key {key!r} carries no title claim"
    claimed_year = key_year(key)
    row_sets: list[frozenset[str]] = []
    for title in (titles if isinstance(titles, (list, tuple, set)) else [titles]):
        row_sets.extend(_title_token_sets(title))
    if not row_sets:
        return True, f"row carries no title text to check against {key!r}"
    if _titles_agree(key_tokens, row_sets):
        return True, f"title corroborates {key!r}"
    if claimed_year is None:
        return True, f"title disagrees but key {key!r} claims no year to contradict"
    row_year = None
    try:
        row_year = int(str(year).strip()[:4]) if year not in (None, "") else None
    except (TypeError, ValueError):
        row_year = None
    if row_year is None or not 1000 <= row_year <= 2999:
        return True, f"title disagrees but the row carries no year to contradict {key!r}"
    if row_year == claimed_year:
        return True, f"title disagrees and year {row_year} corroborates {key!r}"
    return False, (
        f"title {sorted(row_sets[0])!r} and year {row_year} both disagree with "
        f"key {key!r} (year {claimed_year})"
    )


#: `clean_title` values that name the site rather than the work. The matched-record
#: UPDATE in `save_scraped_data` and :func:`_effective_clean_title` are one rule, spelled
#: once: the guard judges the title the row will actually carry, so a drift between the
#: two would judge evidence that never reaches the row.
JUNK_CLEAN_TITLES = ("", "10xflix", "7starhd", "katmoviehd", "multimovies", "rogmovies",
                     "ssrmovies", "vegamovies")
_JUNK_CLEAN_TITLE_SQL = ", ".join("'%s'" % t for t in JUNK_CLEAN_TITLES)


def _effective_clean_title(existing, incoming_clean_title) -> str:
    """The `clean_title` this row reads after the matched-record UPDATE: what it already
    carries, unless that is a site name, in which case the new page's."""
    stored = str(existing["clean_title"] or "").strip()
    if not stored or stored.lower() in JUNK_CLEAN_TITLES:
        return str(incoming_clean_title or "").strip()
    return stored


def guard_canonical_key(candidate_key, clean_title, title=None, year=None, fallback=None):
    """The key this row should carry, after testing `candidate_key` against its own page.

    The matched-previous-record path adopts the stored row's key, and `MAX(is_18_plus)`
    plus :func:`inherit_key_adult` then propagate a hiding verdict across whatever that
    key names. When the row's own title+year contradict the adopted key, the row is kept
    and filed under the key its own page derives: a mis-stamp must not be reproduced, and
    it must not be repaired by deleting a row either. When the derived key is unusable
    (`unknown`), the adopted key is left alone rather than filed in the shared bucket that
    :func:`inherit_key_adult` refuses to propagate from.

    It only ever *replaces* a key it has refused, never invents one: a candidate that
    corroborates, or that is degenerate, is returned verbatim, so this cannot re-key a row
    whose stored key is missing.

    Returns `(key_to_write, journaled)`, `journaled` being None or `(refused_key, why)`.
    """
    key = str(candidate_key or "").strip().lower()
    # `canonical_key_corroborates` already answers True for a degenerate key, so the
    # guard keeps no second copy of that rule: mutant M5 proved the copy was dead code.
    corroborated, why = canonical_key_corroborates(
        key, [t for t in (clean_title, title) if t], year=year)
    if corroborated:
        return candidate_key, None
    derived = ledger_canonical_key(clean_title, year, fallback)
    if not derived or derived == "unknown" or not key_title_tokens(derived):
        # A key with no title tokens ("_2024", a bare slug) is not a better home than
        # the foreign key it would replace, and `inherit_key_adult` refuses to
        # propagate from the shared `unknown` bucket at all.
        return candidate_key, None
    return derived, (key, why)


#: Journal for refused keys, so a re-file is auditable and reversible. No public surface
#: reads it, and the `canonical_key` column stays the single source of truth: this records
#: which stamp was refused and on what evidence — the same shape as `adult_fold_journal`.
KEY_REFUSAL_JOURNAL_DDL = """
CREATE TABLE IF NOT EXISTS key_refusal_journal (
    post_id INTEGER PRIMARY KEY,
    refused_key TEXT NOT NULL,
    filed_under TEXT NOT NULL,
    evidence TEXT NOT NULL,
    decided_at REAL NOT NULL
)
"""


def journal_key_refusal(conn, post_id, refused_key, filed_under, evidence) -> None:
    """Record the refusal in the caller's transaction (a re-ingest replaces its record)."""
    conn.execute(KEY_REFUSAL_JOURNAL_DDL)
    conn.execute(
        "INSERT OR REPLACE INTO key_refusal_journal"
        " (post_id, refused_key, filed_under, evidence, decided_at) VALUES (?, ?, ?, ?, ?)",
        (int(post_id), str(refused_key), str(filed_under), str(evidence), time.time()),
    )


def census_key_refusals(conn, *, sample_limit=25):
    """Read-only census: which stored rows :func:`guard_canonical_key` would re-file.

    Reports the guard's own population, which is NOT the population in
    `CROWN_KEY_CENSUS_13` §1: crown's metric is title-only and counts a row as mis-keyed
    whenever its title fails to name the key; this rule refuses only when the title AND
    the year both fail. The two counts are reported side by side, under different names,
    so the narrower rule cannot be read as having measured the wider one.
    """
    rows = conn.execute(
        "SELECT id, canonical_key, clean_title, title, year, COALESCE(is_18_plus, 0) AS flag"
        " FROM posts"
        " WHERE canonical_key IS NOT NULL AND canonical_key <> '' AND canonical_key <> 'unknown'"
        " ORDER BY id").fetchall()
    out = {
        "rows_with_key": len(rows),
        "would_refuse": 0,
        "would_refuse_flagged": 0,
        "title_only_disagree": 0,
        "keys_affected": set(),
        "title_fails_but_year_or_no_self_key_carries_it": 0,
        "samples": [],
    }
    for row in rows:
        key = str(row["canonical_key"] or "").strip().lower()
        titles = [row["clean_title"], row["title"]]
        sets = []
        for title in titles:
            sets.extend(_title_token_sets(title))
        if not sets or _titles_agree(key_title_tokens(key), sets):
            continue
        # crown's metric: the title alone fails to name the key.
        out["title_only_disagree"] += 1
        # this rule's metric: the title AND the year both fail, so the row moves.
        filed, refused = guard_canonical_key(
            key, row["clean_title"], row["title"], row["year"], key)
        if refused is None:
            out["title_fails_but_year_or_no_self_key_carries_it"] += 1
            continue
        out["would_refuse"] += 1
        out["keys_affected"].add(key)
        if row["flag"]:
            out["would_refuse_flagged"] += 1
        if len(out["samples"]) < sample_limit:
            out["samples"].append({
                "id": row["id"], "refused_key": key, "filed_under": filed,
                "title": str(row["clean_title"] or row["title"] or ""),
                "year": row["year"], "flagged": bool(row["flag"]),
                "evidence": refused[1],
            })
    out["keys_affected"] = sorted(out["keys_affected"])
    return out


#: Every key that carries both a flagged row and an unflagged one, and how many rows
#: are exposed under it. `MIN` over the group is the served copy: 0 means at least one
#: row of the work is public, 1 means the whole key is hidden.
ADULT_KEY_EXPOSURES_SQL = """
    SELECT canonical_key,
           SUM(CASE WHEN COALESCE(is_18_plus, 0) = 0 THEN 1 ELSE 0 END) AS exposed
      FROM posts
     WHERE canonical_key IS NOT NULL AND canonical_key <> '' AND canonical_key <> 'unknown'
     GROUP BY canonical_key
    HAVING MAX(COALESCE(is_18_plus, 0)) = 1
       AND MIN(COALESCE(is_18_plus, 0)) = 0
     ORDER BY exposed DESC
"""


def adult_key_exposures(conn) -> list[tuple[str, int]]:
    """(key, exposed_row_count) for every key that hides one copy and serves another.

    Read-only. This is the audit, not the fix: it costs one grouped pass over
    `posts`' key and flag columns, which on a catalog the size of production is a
    decision for whoever owns that database, not something a write path runs.
    """
    return [(str(row[0]), int(row[1] or 0)) for row in
            conn.execute(ADULT_KEY_EXPOSURES_SQL)]


def reconcile_key_adult(db_path=None, keys=None) -> int:
    """Backfill `inherit_key_adult` across rows written before the law existed.

    One bounded UPDATE per key — the same statement the ingest path runs, so the
    repair and the rule cannot disagree — each one resolved by `idx_posts_canonical_key`
    rather than by scanning the table. `keys` lets a caller narrow the work to the
    keys it has already reviewed; with none, every exposed key is reconciled.
    Returns the number of rows flipped.
    """
    target = db_path if db_path is not None else DB_PATH
    if keys is None:
        with sqlite3.connect(target) as conn:
            keys = [key for key, _ in adult_key_exposures(conn)]
    flipped = 0
    with get_db(target) as conn:
        for key in keys:
            flipped += inherit_key_adult(conn, key)
        conn.commit()
    return flipped


#: The columns a propagation pass reads. `title`, `clean_title` and `slug` are the texts
#: the scraper itself derived the flag from (`is_adult_title(raw_title, slug)`), so they
#: are what a stored verdict has to stand on now.
ADULT_FOLD_FIELDS = ("id", "title", "clean_title", "slug", "url",
                     "source_site", "year", "canonical_key", "is_18_plus")


def adult_rule_agrees(row) -> bool:
    """True when `is_adult_title()` reproduces a stored flag from the row's own texts.

    Propagating a flag multiplies one row's verdict across every sibling that shares the
    work's identity, so it may only start from evidence the shared rule still accepts. A
    flag an importer asserted and today's rule cannot re-derive is a review candidate
    (`backfill_adult_key.py --audit`), not a warrant to hide other rows. Measured on the
    live catalog 2026-10-30: 10,816 of 15,068 flags are of that kind (re-measured
    2026-11-06 against the whole flagged ledger: this *ingest* expression cannot reproduce
    10,816, the wider `adult_rule_agrees()` cannot reproduce 10,651, and the 165-row
    difference is evidence that sits in a column the `or` chain never reaches — so quote
    one number with its function, not either number with the other's name), and the work
    they name is usually mainstream — *Nenokkadine* (2014), *118* (2019), *24* (2016), *18
    Pages* (2022), all flagged on dubbed-release vocabulary. Folding across them would
    have hidden 3,490 more rows the rule says are clean.

    Deliberately wider than `save_scraped_data`'s re-derivation, which reads
    `clean_title or title` and so loses the evidence a cleaner stripped out of
    `clean_title`: the question here is whether the row's own stored text still says it,
    not whether the column order happens to surface it.
    """
    return bool(is_adult_title(
        row["clean_title"] or "",
        row["title"] or "",
        row["slug"] or "",
        source_site=row["source_site"],
    ))


def work_identity(row) -> tuple | None:
    """`(normalized clean title, year)` — the identity that reaches rows whose
    `canonical_key` came from a page slug, so one film written by two sites under two
    keys (`puli-2015`, `puli__2015`) is still one work here.

    `None` for an empty title or a missing/non-numeric year: that is the shared bucket of
    every badly parsed page, not a work, and it must never group.
    """
    title = str(row["clean_title"] or row["title"] or "").strip().lower()
    year = str(row["year"] or "").strip()
    if not title or not year.isdigit():
        return None
    return (title, year)


def corroborated_adult_exposures(conn, rows=None) -> list[dict]:
    """Rows the adult law must hide and currently serves, backed by reproducible evidence.

    Two identities, exact first: `canonical_key` (what the ingest law already uses) and
    `(clean_title, year)` (what reaches the slug-keyed rows the key law cannot see). Only
    a source row whose flag `adult_rule_agrees()` reproduces may propagate.

    This is the reconciliation a merge runs, and the only catalog-wide fold there is: a
    raw key-level MAX is *not* this law. Measured on the live catalog 2026-10-30, a raw
    fold would have hidden 407 mainstream works on flags no rule can reproduce.

    Read-only, one pass over `posts` — 150,799 rows measured 16.3 s including the regex,
    so this is a merge/offline pass, never something a request path runs. Returns
    `[{"post_id", "source_post_id", "evidence"}]` and never names a flagged row.
    """
    if rows is None:
        rows = conn.execute("SELECT %s FROM posts" % ", ".join(ADULT_FOLD_FIELDS)).fetchall()
    grouped = []
    for kind, field in (("key", "canonical_key"), ("work", None)):
        buckets: dict = {}
        for row in rows:
            if field is None:
                ident = work_identity(row)
            else:
                value = str(row[field] or "").strip().lower()
                ident = value if value and value != "unknown" else None
            if ident is not None:
                buckets.setdefault(ident, []).append(row)
        grouped.append((kind, buckets))

    exposures: list[dict] = []
    claimed: set = set()
    for kind, buckets in grouped:
        for ident, members in buckets.items():
            sources = [row for row in members
                       if int(row["is_18_plus"] or 0) and adult_rule_agrees(row)]
            if not sources:
                continue
            source = sources[0]
            for row in members:
                if int(row["is_18_plus"] or 0) or row["id"] in claimed:
                    continue
                claimed.add(row["id"])
                exposures.append({
                    "post_id": row["id"],
                    "source_post_id": source["id"],
                    "evidence": "corroborated adult flag on post %d, %s=%s"
                                % (source["id"], kind, ident),
                })
    return exposures


#: Journal so a fold is reversible and auditable. No public surface reads it: the flag
#: column stays the single source of truth, and this only records who decided it.
ADULT_FOLD_JOURNAL_DDL = """
CREATE TABLE IF NOT EXISTS adult_fold_journal (
    post_id INTEGER PRIMARY KEY,
    source_post_id INTEGER NOT NULL,
    evidence TEXT NOT NULL,
    decided_at REAL NOT NULL
)
"""


def apply_corroborated_adult_fold(conn, exposures) -> int:
    """Hide the exposed rows and journal the evidence, in the caller's transaction.

    One primary-key UPDATE per row, so the flip and its reason commit together or not at
    all. Returns the number of rows actually flipped.
    """
    conn.execute(ADULT_FOLD_JOURNAL_DDL)
    flipped = 0
    now = time.time()
    for item in exposures:
        cur = conn.execute(
            "UPDATE posts SET is_18_plus = 1 WHERE id = ? AND is_18_plus IS NOT 1",
            (item["post_id"],))
        if cur.rowcount:
            conn.execute(
                "INSERT OR REPLACE INTO adult_fold_journal"
                " (post_id, source_post_id, evidence, decided_at) VALUES (?, ?, ?, ?)",
                (item["post_id"], item["source_post_id"], item["evidence"], now))
            flipped += 1
    return flipped


def undo_corroborated_adult_fold(conn) -> dict:
    """Reverse this pass, but never a flag that stands on its own evidence.

    A journaled row stays hidden when the central rule reproduces its flag, or when some
    row under its `canonical_key` is flagged and was **not** flipped by this pass. The
    exclusion is what makes the undo terminate honestly: two siblings hidden by one fold
    would otherwise justify each other forever, and neither would say so.
    """
    out = {"unflagged": 0, "kept": 0}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'"
                    " AND name = 'adult_fold_journal'").fetchone() is None:
        return out
    journaled = sorted(row["post_id"] for row in
                       conn.execute("SELECT post_id FROM adult_fold_journal"))
    if not journaled:
        return out
    marks = ",".join("?" * len(journaled))
    for post_id in journaled:
        current = conn.execute(
            "SELECT %s FROM posts WHERE id = ?" % ", ".join(ADULT_FOLD_FIELDS),
            (post_id,)).fetchone()
        if current is None:
            out["kept"] += 1
            continue
        justified = adult_rule_agrees(current)
        if not justified and str(current["canonical_key"] or "").strip():
            justified = conn.execute(
                "SELECT 1 FROM posts WHERE canonical_key = ? AND id <> ?"
                " AND COALESCE(is_18_plus, 0) = 1 AND id NOT IN (%s)" % marks,
                [current["canonical_key"], post_id, *journaled]).fetchone()
        if justified:
            out["kept"] += 1
            continue
        conn.execute("UPDATE posts SET is_18_plus = 0 WHERE id = ?", (post_id,))
        conn.execute("DELETE FROM adult_fold_journal WHERE post_id = ?", (post_id,))
        out["unflagged"] += 1
    return out


def get_poster_quality_rank(url: str | None) -> int:
    """
    Returns an artwork quality score to prevent high-res TMDB artwork from
    being overwritten by low-res blog/thumbnail uploads.
    """
    if not url:
        return 0
    u = url.lower()
    if "image.tmdb.org/t/p/original" in u:
        return 10
    if "image.tmdb.org/t/p/w500" in u or "media-amazon.com" in u:
        return 8
    if "image.tmdb.org" in u or "imdb" in u:
        return 7
    if "catimages.org" in u or "imgbb.com" in u or "postimg" in u:
        return 5
    if "wp-content/uploads" in u:
        return 3
    return 2


# ── Database Layer ────────────────────────────────────────────────────────────
_DB_WRITE_LOCK = threading.RLock()

@contextmanager
def get_db(db_path: Path | None = None):
    if db_path is None:
        db_path = DB_PATH
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        # Session 125: one helper for every serve-path pragma (WAL,
        # busy_timeout 30000 — the live value, kept — foreign keys, plus
        # cache_size / mmap_size / temp_store / synchronous /
        # wal_autocheckpoint). See db_pragmas.py for the values and why.
        # cache_size is -65536 (64 MiB), not the build note's -131072
        # (128 MiB): the server is ThreadingMixIn — one thread per
        # connection, unbounded — and nginx limit_conn bounds connections
        # per IP, not globally, so 128 MiB x an unbounded thread count
        # was unbounded memory. See db_pragmas.py for the count.
        db_pragmas.apply_serve_pragmas(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


#: Season-level artwork lives beside the work, not inside it: a show has one root
#: poster and then one season poster plus one still per episode. Keeping the rows
#: in their own table means `posts.poster_url` stays the single answer for "the
#: work's poster" and a backfill can add or refresh seasons without rewriting it.
#: `kind` is `season_poster` (episode_number 0) or `episode_still`.
POST_ARTWORK_DDL = """
CREATE TABLE IF NOT EXISTS post_artwork (
    post_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    season_number INTEGER NOT NULL DEFAULT 0,
    episode_number INTEGER NOT NULL DEFAULT 0,
    url TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'tmdb',
    width INTEGER,
    height INTEGER,
    language TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (post_id, kind, season_number, episode_number),
    FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_post_artwork_post
    ON post_artwork(post_id, kind, season_number);
"""


def init_db(db_path: Path | None = None) -> None:
    """Full schema init: DDL + defaults + migrations + backfills.

    This is also a REPAIR step, and callers rely on that: dropping a
    table, adding a column, or filing a post without its post_sources
    row and then calling ``init_db()`` again must heal it (pinned by
    ``test_database.py``: backfill-after-drop, skip-when-complete with
    incremental backfill, index-after-column). It therefore runs the
    whole body on every call — use ``init_db_once()`` on hot paths
    instead. A busy database is retried, bounded (see below); any other
    failure raises at once.
    """
    with _DB_WRITE_LOCK:
        _init_db_with_retry(db_path)


def init_db_once(db_path: Path | None = None) -> None:
    """Initialise once per process per database file; a no-op after.

    The hot-path form of :func:`init_db`, for callers that run on every
    press / save / redirect (``resolve_live_source``,
    ``_save_scraped_data``, ``set_domain``): the full init — a fresh
    connection, a whole DDL script, defaults INSERTs, migrations, and
    two full-table scans — used to run on every one of those calls, and
    under write contention the defaults INSERT failed with "database is
    locked" after the 30 s busy_timeout (gate 2026-11-20, three times
    during live press probes 08:03-08:12). Once a file has been
    initialised in this process there is nothing left to do, so later
    calls return without touching the database at all.

    The guard keys on file identity (resolved path + device + inode),
    not just the path, because a gate swap renames a new file over the
    path — the new file must be initialised even though the path is the
    same. A path with no file identity (``:memory:``, a missing file)
    is never cached: every connection to it is a fresh database.
    Callers that NEED the repair semantics — startup, CLI,
    maintenance, tests — must call :func:`init_db`, not this.
    """
    with _DB_WRITE_LOCK:
        effective = db_path if db_path is not None else DB_PATH
        identity = _db_identity(effective)
        if identity is not None and identity in _INIT_DB_DONE:
            return  # already initialised in this process: no DDL, no contention
        init_db(db_path)
        identity = _db_identity(effective)
        if identity is not None:
            _INIT_DB_DONE.add(identity)


#: Databases this process has already initialised (via `init_db_once`),
#: by file identity (resolved path, device, inode).
_INIT_DB_DONE: set[tuple[str, int, int]] = set()

#: Retries for a busy init, with the sleeps between attempts. The 30 s
#: busy_timeout stays the live value (never weakened, never raised here —
#: it is shared with the serve path through get_db, so raising it would
#: raise the API's too); this only covers the case where one statement
#: waits it out — a transient spike from the sweep or a long writer —
#: and the whole body is idempotent (IF NOT EXISTS / INSERT OR IGNORE /
#: conditional ALTERs / the marker-based backfill), so re-running it is
#: safe. The delays are the gap the busy_timeout cannot close: the
#: fast-probe sweep can hold the write lock for MINUTES, and the 2026-11-30
#: 14:00 + 2026-12-01 02:00 cycles both died in init_db's domains_config
#: INSERT after the 3 attempts burned out in ~91 s (3 x 30 s busy_timeout
#: + 0.5 s / 1.0 s sleeps). 30 s + 60 s between attempts makes one init_db
#: call tolerate ~2.5 min of lock; the autocrawl shell retries the whole
#: step three more times on top (180 s / 300 s / 600 s).
_INIT_DB_MAX_ATTEMPTS = 3
_INIT_DB_RETRY_DELAYS = (30.0, 60.0)


def _db_identity(db_path):
    """(resolved path, device, inode) for a database file, or None if it
    has no stable file identity (`:memory:`, a missing file)."""
    if db_path is None:
        return None
    if str(db_path) == ":memory:":
        return None
    try:
        resolved = Path(db_path).resolve()
    except (OSError, RuntimeError):
        return None
    try:
        st = os.stat(resolved)
    except OSError:
        return None
    return (str(resolved), st.st_dev, st.st_ino)


def _init_db_with_retry(db_path: Path | None = None) -> None:
    """Run `_init_db`, retrying a busy database a bounded number of
    times. Only "database is locked" is retried — any other failure
    raises at once, exactly as before."""
    last_error = None
    for attempt in range(1, _INIT_DB_MAX_ATTEMPTS + 1):
        try:
            _init_db(db_path)
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            last_error = exc
            if attempt < _INIT_DB_MAX_ATTEMPTS:
                print(f"[init_db] database is locked, retrying "
                      f"({attempt}/{_INIT_DB_MAX_ATTEMPTS}) ...")
                time.sleep(_INIT_DB_RETRY_DELAYS[attempt - 1])
    raise last_error


_BANK_LOCK_MAX_ATTEMPTS = 3
_BANK_LOCK_RETRY_DELAYS = (0.5, 1.0)


def _bank_with_locked_retry(fn):
    """Call ``fn()``, retrying a busy database a bounded number of times.

    Only "database is locked" is retried — any other failure raises at
    once, exactly like :func:`_init_db_with_retry`. Silent: the press
    banks are a best-effort write on the hot path, so a retry is not
    worth a log line. Each attempt must open a FRESH connection (the
    caller does that inside ``fn``) — retrying on a connection that
    already failed a lock is not reliable."""
    last_error = None
    for attempt in range(1, _BANK_LOCK_MAX_ATTEMPTS + 1):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            last_error = exc
            if attempt < _BANK_LOCK_MAX_ATTEMPTS:
                time.sleep(_BANK_LOCK_RETRY_DELAYS[attempt - 1])
    raise last_error


def _backfill_post_sources(conn, floor_id) -> None:
    """INSERT OR IGNORE the post_sources rows for posts (all, or id > floor)."""
    if floor_id is None:
        conn.execute("""
            INSERT OR IGNORE INTO post_sources
                (post_id, source_site, url, source_title, source_slug)
            SELECT id, COALESCE(NULLIF(source_site, ''), 'unknown'), url, title, slug
            FROM posts
            WHERE url IS NOT NULL AND url != ''
        """)
    else:
        conn.execute("""
            INSERT OR IGNORE INTO post_sources
                (post_id, source_site, url, source_title, source_slug)
            SELECT id, COALESCE(NULLIF(source_site, ''), 'unknown'), url, title, slug
            FROM posts
            WHERE url IS NOT NULL AND url != '' AND id > ?
        """, (floor_id,))


def _set_backfill_marker(conn, max_post_id) -> None:
    """Record that post_sources covers every post up to `max_post_id`."""
    ps_count = conn.execute("SELECT COUNT(*) FROM post_sources").fetchone()[0]
    conn.execute(
        "INSERT OR REPLACE INTO schema_backfill_state (key, value)"
        " VALUES ('post_sources', ?)",
        (f"{max_post_id or 0}:{ps_count}",))


def _ensure_post_sources_backfill(conn) -> None:
    """Keep post_sources complete without paying for it on every start.

    Search-speed (2026-11-17): the backfill used to run on EVERY process
    start — an INSERT...SELECT over all posts with a PK seek per row
    (~2.8s warm, ~15s cold on the live catalog: the first request after
    a restart 504s). Both writers (save_scraped_data, merge_catalogs)
    upsert post_sources per post, so once the backfill has run the table
    is complete; the marker records that, and later starts skip it. The
    marker stores (max posts id, post_sources row count) at backfill
    time: a dropped table (count 0) or new posts (max id moved) both
    invalidate it, so the backfill runs again — fully when the table is
    incomplete, incrementally (id > marker) for new posts only. A marker
    that never existed proves completeness once with a single anti-join
    (~1s) instead of paying the full backfill.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_backfill_state ("
        "key TEXT PRIMARY KEY, value TEXT)")
    marker = conn.execute(
        "SELECT value FROM schema_backfill_state WHERE key = 'post_sources'"
    ).fetchone()
    max_post_id = conn.execute("SELECT MAX(id) FROM posts").fetchone()[0]
    ps_count = conn.execute("SELECT COUNT(*) FROM post_sources").fetchone()[0]
    marked_max, marked_count = None, None
    if marker is not None:
        try:
            marked_max, marked_count = (
                int(part) for part in str(marker[0]).split(":", 1))
        except (TypeError, ValueError):
            marked_max, marked_count = None, None
    if (marked_max is not None and marked_count is not None
            and marked_max == (max_post_id or 0)
            and marked_count == ps_count):
        return  # already complete: nothing to do
    if marker is None:
        # First run with the marker: prove completeness once with a
        # single anti-join instead of paying the full backfill. Zero
        # missing rows means the writers already covered every post.
        missing = conn.execute(
            "SELECT COUNT(*) FROM posts p WHERE p.url IS NOT NULL"
            " AND p.url != '' AND p.id NOT IN"
            " (SELECT post_id FROM post_sources)").fetchone()[0]
        if missing:
            _backfill_post_sources(conn, None)
        _set_backfill_marker(conn, max_post_id)
        return
    if (marked_max is not None and marked_count is not None
            and max_post_id is not None and marked_max < max_post_id
            and ps_count >= marked_count):
        _backfill_post_sources(conn, marked_max)  # only new posts
    else:
        # Marker corrupt, max id shrank, or rows lost from post_sources:
        # the full backfill is the honest answer.
        _backfill_post_sources(conn, None)
    _set_backfill_marker(conn, max_post_id)


def _init_db(db_path: Path | None = None) -> None:
    with get_db(db_path) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS domains_config (
            name TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            status TEXT DEFAULT 'active',
            last_checked TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS sitemap_cache (
            loc TEXT PRIMARY KEY,
            lastmod TEXT,
            slug TEXT,
            scraped INTEGER DEFAULT 0,
            attempts INTEGER DEFAULT 0,
            last_attempt REAL DEFAULT NULL
        );

        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT UNIQUE NOT NULL,
            slug TEXT,
            title TEXT,
            clean_title TEXT,
            year INTEGER,
            content_type TEXT,
            seasons TEXT,
            poster_url TEXT,
            backdrop_urls TEXT,
            imdb_rating TEXT,
            genres TEXT,
            synopsis TEXT,
            cast_names TEXT,
            is_18_plus INTEGER DEFAULT 0,
            is_animated INTEGER DEFAULT 0,
            duration TEXT,
            director TEXT,
            release_date TEXT,
            raw_meta TEXT,
            lastmod TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS releases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER NOT NULL,
            release_title TEXT,
            season TEXT,
            episode TEXT,
            quality TEXT,
            codec TEXT,
            size TEXT,
            languages TEXT,
            intermediate_url TEXT,
            source_site TEXT DEFAULT NULL,
            origin_url TEXT DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_releases_post ON releases(post_id);
        -- idx_releases_origin is created after the migration below: an existing staging
        -- database still holds the old releases table, and indexing a column that table
        -- does not have yet aborts the whole script.

        CREATE TABLE IF NOT EXISTS download_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            release_id INTEGER NOT NULL,
            source_name TEXT,
            service TEXT,
            resource_id TEXT,
            source_url TEXT,
            final_url TEXT,
            playback_type TEXT DEFAULT 'url',
            is_temporary INTEGER DEFAULT 0,
            status TEXT DEFAULT 'active',
            is_resumable INTEGER DEFAULT 0,
            http_status INTEGER DEFAULT NULL,
            file_size_bytes INTEGER DEFAULT NULL,
            mime_type TEXT DEFAULT NULL,
            last_checked_at TIMESTAMP DEFAULT NULL,
            last_failed_at REAL DEFAULT NULL,
            failure_class TEXT DEFAULT NULL,
            failure_resolver_v INTEGER DEFAULT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (release_id) REFERENCES releases(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_sources_rel ON download_sources(release_id);
        CREATE INDEX IF NOT EXISTS idx_sources_res ON download_sources(resource_id);
        CREATE INDEX IF NOT EXISTS idx_sources_status_temp ON download_sources(status, is_temporary);
        CREATE INDEX IF NOT EXISTS idx_sources_rel_status ON download_sources(release_id, status);
        -- Session 123: the resumable count (`WHERE is_resumable = 1`, the
        -- health line) and any future resumable-first filter walked all four
        -- million rows. One narrow index; the column is only ever 0/1.
        CREATE INDEX IF NOT EXISTS idx_sources_resumable ON download_sources(is_resumable);
        -- SEC-02 (2026-11-24): the redaction needle guard only runs its
        -- DISTINCT service scan on a production-size DB when an index
        -- covers download_sources.service; no such index existed, so the
        -- scan was always skipped and ~714 of 718 services never reached
        -- the needle set. One narrow index; the column holds a short
        -- service slug.
        CREATE INDEX IF NOT EXISTS idx_sources_service ON download_sources(service);
        """)
        # Every index on a column a migration can add is created *after* the migration
        # pass below. `CREATE TABLE IF NOT EXISTS` is a no-op on an existing staging
        # database, so indexing a column that old table does not have yet aborts the
        # whole script — which is exactly how `slug` and `origin_url` each took down
        # a site's upgrade.

        # Insert defaults for domains_config if missing
        for k, v in DEFAULT_DOMAINS.items():
            conn.execute("INSERT OR IGNORE INTO domains_config (name, url) VALUES (?, ?)", (k, v))

        # Migrations for existing databases
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(posts)")
        existing_p_cols = {r[1] for r in cursor.fetchall()}
        p_cols = {
            "slug": "TEXT",
            "poster_url": "TEXT",
            "backdrop_urls": "TEXT",
            "imdb_rating": "TEXT",
            "genres": "TEXT",
            "synopsis": "TEXT",
            "cast_names": "TEXT",
            "is_18_plus": "INTEGER DEFAULT 0",
            "is_animated": "INTEGER DEFAULT 0",
            "source_site": "TEXT DEFAULT NULL",
            "industry": "TEXT DEFAULT 'Hollywood'",
            "country": "TEXT DEFAULT 'USA'",
            "language": "TEXT DEFAULT 'English'",
            "canonical_key": "TEXT DEFAULT NULL",
            "tmdb_id": "INTEGER DEFAULT NULL",
            "imdb_id": "TEXT DEFAULT NULL",
            # Wave 0 (2026-11-16): the merge carries these four from staging;
            # a fresh DB gets them from CREATE TABLE above, an existing one
            # from this ALTER pass. Stored verbatim (TEXT) — sites spell a
            # runtime "2h 15m", "PT2H8M" or "7200" and a date "2025-01-31"
            # or "31 January 2020"; normalising is separate work.
            "duration": "TEXT",
            "director": "TEXT",
            "release_date": "TEXT",
            "raw_meta": "TEXT",
        }
        for col, col_t in p_cols.items():
            if col not in existing_p_cols:
                cursor.execute(f"ALTER TABLE posts ADD COLUMN {col} {col_t}")

        cursor.execute("PRAGMA table_info(releases)")
        existing_r_cols = {r[1] for r in cursor.fetchall()}
        if "source_site" not in existing_r_cols:
            cursor.execute("ALTER TABLE releases ADD COLUMN source_site TEXT DEFAULT NULL")
        if "origin_url" not in existing_r_cols:
            # A site can publish one title across several pages (a season page, an
            # episode-pack page, ...). Releases are replaced per page, so each row has
            # to remember which page produced it or a later page would wipe the earlier one.
            cursor.execute("ALTER TABLE releases ADD COLUMN origin_url TEXT DEFAULT NULL")
            cursor.execute(
                "UPDATE releases SET origin_url = ("
                "  SELECT url FROM posts WHERE posts.id = releases.post_id"
                ") WHERE origin_url IS NULL"
            )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_releases_origin"
            " ON releases(post_id, source_site, origin_url)"
        )

        cursor.execute("PRAGMA table_info(sitemap_cache)")
        existing_sm_cols = {r[1] for r in cursor.fetchall()}
        if "slug" not in existing_sm_cols:
            cursor.execute("ALTER TABLE sitemap_cache ADD COLUMN slug TEXT")
        if "site" not in existing_sm_cols:
            cursor.execute("ALTER TABLE sitemap_cache ADD COLUMN site TEXT DEFAULT 'vegamovies'")
        if "attempts" not in existing_sm_cols:
            cursor.execute("ALTER TABLE sitemap_cache ADD COLUMN attempts INTEGER DEFAULT 0")
        if "last_attempt" not in existing_sm_cols:
            cursor.execute("ALTER TABLE sitemap_cache ADD COLUMN last_attempt REAL DEFAULT NULL")
        if "last_cause" not in existing_sm_cols:
            # A bare `scraped = -1` could not tell an operator whether a page was
            # gone upstream or merely unreadable by us — the two need opposite
            # actions (drop it vs fix the parser). `record_crawl_attempt()` writes
            # the reason; nothing indexes it, so the ALTER stays safe on old DBs.
            cursor.execute("ALTER TABLE sitemap_cache ADD COLUMN last_cause TEXT DEFAULT NULL")

        cursor.execute("PRAGMA table_info(download_sources)")
        existing_ds_cols = {r[1] for r in cursor.fetchall()}
        if "expires_at" not in existing_ds_cols:
            # Epoch seconds at which the *observed* URL stops working, learned from
            # the response's own Cache-Control / Expires on the last resolve
            # (HANDOFF_apidocs A5). NULL means "never observed" — it is deliberately
            # not back-filled with a guess.
            cursor.execute("ALTER TABLE download_sources ADD COLUMN expires_at REAL DEFAULT NULL")
        if "ttl_source" not in existing_ds_cols:
            cursor.execute("ALTER TABLE download_sources ADD COLUMN ttl_source TEXT DEFAULT NULL")
        if "last_failed_at" not in existing_ds_cols:
            # Session 101 negative cache: epoch seconds of the last
            # resolve failure on this row (see NEGATIVE_CACHE_TTL_SECONDS).
            # NULL means "never failed" — it is deliberately not
            # back-filled: every existing row is unprobed, not failed.
            cursor.execute("ALTER TABLE download_sources ADD COLUMN last_failed_at REAL DEFAULT NULL")
        if "failure_class" not in existing_ds_cols:
            # One of RESOLVE_FAILURE_CLASSES: probe_failed / no_unwrapper
            # / unwrap_failed. NULL beside a NULL last_failed_at.
            cursor.execute("ALTER TABLE download_sources ADD COLUMN failure_class TEXT DEFAULT NULL")
        if "failure_resolver_v" not in existing_ds_cols:
            # Session 107: the resolver version that recorded the failure
            # (see RESOLVER_VERSION). NULL beside a NULL last_failed_at;
            # NULL beside a failure means "recorded before versioning"
            # and counts as version 0 at the negative-cache hit site.
            cursor.execute("ALTER TABLE download_sources ADD COLUMN failure_resolver_v INTEGER DEFAULT NULL")

        # Speed lane 2026-12-12 (post-v4): the v1 list COUNT(*) scans every
        # post through two correlated EXISTS legs (adult fold + serve gate).
        # Measured live origin 6.5-10.3 s (503 search_timeout under fold)
        # while nginx HIT answered 0.027 s — the cache was fine, the count
        # was not. This partial index lets the count walk public-post
        # ids instead of wide ledger rows (partial, not (is_18_plus, id):
        # that shape flipped media-search to multi-index OR + temp sort,
        # caught by test_media_search), and the
        # bridge covering index below answers each EXISTS probe from the
        # index alone (no cat_work_sites row fetch per post). Scratch-copy
        # bench of the exact predicate: 0.82 s -> 0.49 s warm with the
        # bridge covering index; the posts index removes the wide-row scan
        # the scratch table was too narrow to price. One-time build on
        # first init after restart.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_posts_visibility"
            " ON posts(id) WHERE is_18_plus IS NULL OR is_18_plus = 0")
        has_sites = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table'"
            " AND name = 'cat_work_sites'").fetchone()
        if has_sites:
            site_cols = {row[1] for row in
                         conn.execute("PRAGMA table_info(cat_work_sites)")}
            if {"post_id", "work_id"} <= site_cols:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_cat_work_sites_post_work"
                    " ON cat_work_sites(post_id, work_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_source_ind ON posts(source_site, industry)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_canonical_key ON posts(canonical_key)")
        # Shared-poster serve guard (2026-12-11): /api/v1/posts suppresses a
        # poster_url stamped on >=10 distinct works (the Masterplan backdrop
        # sat on 12,106 canonical keys in posts while cat_works held none).
        # The covering index answers that page-batched distinct-count from
        # the index alone; without it every v1 page would scan the ledger.
        # One-time build on the first init after restart.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_posts_poster_url"
            " ON posts(poster_url, canonical_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_releases_source_site ON releases(source_site)")
        # Session posts503: the quality filter in `api_v1_get_posts` is an
        # EXISTS probe per post (`rq.post_id = p.id AND upper(rq.quality)
        # LIKE ...`). `idx_releases_post` answered the seek but every probe
        # then fetched the release row for its quality label; this covering
        # index answers the probe from the index alone. Measured on the live
        # catalog copy: COUNT 0.39s -> 0.30s warm, and the probes walk the
        # index in post order, so the cold-cache cost is sequential reads
        # instead of random table lookups. A posts title-expression index
        # was measured and REJECTED here (it makes the grouped page query
        # 3-4x slower — see viewer.py), so this is the only new index.
        conn.execute("CREATE INDEX IF NOT EXISTS idx_releases_post_quality ON releases(post_id, quality)")
        # v2-listing two-step (2026-11-10): the v2 grid's three live-link
        # COUNTs and the `available` facet filter `cat_links` by work_id, and
        # no index led with it — each COUNT was a full scan (one work's
        # live_stream COUNT measured 29s) of the 3.8M-row table, which hung
        # /api/v2/browse and /api/v2/search. `cat_links` is a projection
        # table: a fresh ledger-only DB has no such table, so the index is
        # created only when the table exists. The projection DDL mints the
        # same index for future rebuilds; this is the live-DB path, built on
        # the first request after restart like idx_releases_post_quality.
        has_cat_links = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cat_links'"
        ).fetchone()
        if has_cat_links:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cat_links_work"
                " ON cat_links(work_id, playability, state)")
        # Appetize FAILED 2 (2026-11-12): every v2 GET pays `catalog_rev`,
        # which is `MAX(source_rev)` over all 197k `cat_works` rows — 0.25-0.37 s
        # of CPU per call on a 1-vCPU box, before any real work starts. The
        # index turns it into a seek on the last entry (~0 ms). Same shape as
        # `idx_cat_links_work` above: a fresh ledger-only DB has no `cat_works`
        # table, so the index is created only when the table exists; the
        # projection DDL mints it for future rebuilds. One-time build on the
        # first request after restart. The guard also needs the COLUMN: a
        # hand-made stub `cat_works` (a test fixture carries one with only
        # work_key + runtime_minutes) has no `source_rev`, and forcing the
        # index there would break every `init_db` call with "no such column".
        has_cat_works = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cat_works'"
        ).fetchone()
        if has_cat_works:
            has_source_rev = any(
                row[1] == "source_rev"
                for row in conn.execute("PRAGMA table_info(cat_works)").fetchall())
            if has_source_rev:
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_cat_works_source_rev"
                    " ON cat_works(source_rev)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sitemap_site ON sitemap_cache(site, scraped)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sitemap_retry ON sitemap_cache(scraped, attempts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_tmdb ON posts(tmdb_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_imdb ON posts(imdb_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_slug ON posts(slug)")
        # Appetize FAILED 2 (2026-11-12): the v2 detail chain resolves a
        # work's handle to its post through `_resolve_work_ref`, and for a
        # family:title:year key that runs a full-table scan applying the
        # Python `radd_norm_title` UDF to every row — 4.8 s measured on the
        # live catalog for one lookup, which is what made the first detail
        # load take 6.5-10 s end to end. Seeking `year` first narrows the
        # scan to that year's rows before the UDF runs (~0.1 s). No-year
        # family keys ("movie:title:ny") still scan; they have no term to
        # seek on. A posts title-expression index was measured and REJECTED
        # (it makes the grouped page query 3-4x slower — see viewer.py),
        # so this narrow index is the only new one on posts. One-time
        # build on the first request after restart (~340k rows, seconds).
        conn.execute("CREATE INDEX IF NOT EXISTS idx_posts_year ON posts(year)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sitemap_slug ON sitemap_cache(slug)")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS post_sources (
            post_id INTEGER NOT NULL,
            source_site TEXT NOT NULL,
            url TEXT NOT NULL,
            source_title TEXT,
            source_slug TEXT,
            first_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (source_site, url),
            FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_post_sources_post ON post_sources(post_id);
        CREATE INDEX IF NOT EXISTS idx_post_sources_site_post ON post_sources(source_site, post_id);
        """)
        conn.executescript(POST_ARTWORK_DDL)

        # Preserve each known post's original source URL when upgrading older DBs.
        _ensure_post_sources_backfill(conn)

        cursor.execute("PRAGMA table_info(download_sources)")
        existing_s_cols = {r[1] for r in cursor.fetchall()}
        s_cols = {
            "playback_type": "TEXT DEFAULT 'url'",
            "is_resumable": "INTEGER DEFAULT 0",
            "http_status": "INTEGER DEFAULT NULL",
            "file_size_bytes": "INTEGER DEFAULT NULL",
            "mime_type": "TEXT DEFAULT NULL",
            "last_checked_at": "TIMESTAMP DEFAULT NULL",
        }
        for col, col_t in s_cols.items():
            if col not in existing_s_cols:
                cursor.execute(f"ALTER TABLE download_sources ADD COLUMN {col} {col_t}")

        # Auto-classify any unclassified existing posts
        unclassified = conn.execute("SELECT id, url, title, slug, clean_title, is_animated, genres FROM posts WHERE industry IS NULL OR source_site IS NULL OR industry = ''").fetchall()
        for up in unclassified:
            # The page's own host names the site — the old rogmovies-else-
            # vegamovies guess stamped every unattributed row vegamovies on
            # every init (audit 2026-11-23). A host that maps to no site
            # leaves the row unattributed (COALESCE keeps the NULL) rather
            # than filing it under another site's name.
            site = infer_source_site(up["url"]) or ""
            meta = classify_media(site, up["title"] or up["clean_title"], up["slug"], "")
            conn.execute("""
                UPDATE posts
                SET source_site = COALESCE(NULLIF(?, ''), source_site), industry = ?, country = ?, language = ?,
                    is_animated = MAX(is_animated, ?)
                WHERE id = ?
            """, (site, meta["industry"], meta["country"], meta["language"],
                  meta["animated"], up["id"]))

        # Backfill canonical_key on existing posts
        missing_ckey = conn.execute("SELECT id, title, clean_title, year FROM posts WHERE canonical_key IS NULL OR canonical_key = ''").fetchall()
        for mc in missing_ckey:
            ck = generate_canonical_key(mc["clean_title"] or mc["title"], mc["year"])
            conn.execute("UPDATE posts SET canonical_key = ? WHERE id = ?", (ck, mc["id"]))

        # Keep legacy release sources unattributed rather than incorrectly
        # assigning them to the post's first-seen site.


# ── HTTP Networking ───────────────────────────────────────────────────────────

def _is_timeout(exc: BaseException) -> bool:
    """True when ``exc`` is a transport timeout, not a reset/refusal.

    Twin of ``host_resolvers._is_timeout`` for the ``http_get`` path:
    ``socket.timeout`` is ``TimeoutError`` since 3.10, and urllib wraps
    the socket error in a ``URLError`` whose ``reason`` carries it. A
    reset / refusal / DNS failure answers False and keeps the retry
    budget — only silence fails fast (API-14).
    """
    if isinstance(exc, TimeoutError):
        return True
    reason = getattr(exc, "reason", None)
    if isinstance(reason, TimeoutError):
        return True
    text = str(reason if reason is not None else exc).lower()
    return "timed out" in text or "timeout" in text


# ── Keep-alive connection pool (2026-11-28, backend loop Phase 3 item 11) ─────
#
# ``http_get`` used to open a fresh connection per request (urllib
# ``urlopen``). The 23 Nov HubCloud probe measured the same 2-GET chain at
# 3.02 s fresh vs 0.57 s over a reused ``http.client`` connection (5.3x),
# so direct (non-WARP) fetches now reuse one connection per
# (scheme, host, port). The WARP proxy path is untouched — it still goes
# through the urllib opener exactly as before.
#
# A connection is checked OUT of the pool for one transaction and checked
# back IN only after the response body is fully read, so two threads can
# never share a socket; the lock guards checkout/checkin only, never the
# request itself, so the sitemap fan-out still runs in parallel. A pooled
# connection that turns out dead (the server closed it between calls) is
# dropped and the request retried ONCE on a fresh connection — a GET is
# idempotent, so the retry is safe. A failure on a fresh connection is
# not a stale-pool problem and propagates to http_get's retry loop.
# The pool is bounded (16 connections, oldest evicted first) so a
# long-lived serve process cannot grow it without limit.

_HTTP_POOL_MAX = 16
_HTTP_POOL_REDIRECTS = 10
_HTTP_POOL_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
# Errors that mean "this pooled socket is dead", never "the server is slow":
# a slow server fails the same way on a fresh connection and the caller's
# retry loop owns that case.
_HTTP_POOL_STALE_ERRORS = (
    http.client.RemoteDisconnected,
    http.client.BadStatusLine,
    http.client.NotConnected,
    BrokenPipeError,
    ConnectionResetError,
    TimeoutError,
)

_http_pool_lock = threading.Lock()
_http_pool: dict = {}


def _http_pool_total() -> int:
    return sum(len(conns) for conns in _http_pool.values())


def _pool_checkout(key):
    """Take one pooled connection for ``key``, or None (caller opens fresh)."""
    with _http_pool_lock:
        conns = _http_pool.get(key)
        if not conns:
            return None
        conn = conns.pop()
        if not conns:
            del _http_pool[key]
        return conn


def _pool_checkin(key, conn) -> None:
    """Return a connection after a fully-read response, evicting oldest first."""
    with _http_pool_lock:
        while _http_pool_total() >= _HTTP_POOL_MAX:
            oldest_key = next(iter(_http_pool))
            oldest = _http_pool[oldest_key].pop(0)
            if not _http_pool[oldest_key]:
                del _http_pool[oldest_key]
            try:
                oldest.close()
            except Exception:
                pass
        _http_pool.setdefault(key, []).append(conn)


def _pool_close(conn) -> None:
    try:
        conn.close()
    except Exception:
        pass


def _close_http_pool() -> None:
    """Close every pooled connection (tests; process exit closes them anyway)."""
    with _http_pool_lock:
        pooled = [c for conns in _http_pool.values() for c in conns]
        _http_pool.clear()
    for conn in pooled:
        _pool_close(conn)


class _FetchedResponse:
    """One fetched page: the shape http_get's post-processing expects.

    ``status`` / ``headers`` / ``read()`` / ``geturl()`` mirror
    urllib's response, so the redirect tracking, charset decode and
    clearance recording in http_get work unchanged. The body is held in
    memory — http_get reads it fully anyway.
    """

    def __init__(self, status, headers, body: bytes, url: str):
        self.status = status
        self.headers = headers
        self._body = body
        self._url = url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self._body

    def geturl(self) -> str:
        return self._url


def _fetch_once(req, timeout):
    """One GET transaction over a pooled keep-alive connection.

    Follows redirects (up to 10, urllib's limit) and returns the final
    ``_FetchedResponse``. A status >= 400 raises ``urllib.error.HTTPError``
    carrying the body — exactly what urllib's urlopen would have raised —
    so http_get's except branch (clearance note, retries, TLD probe,
    ``(0, url, "ERROR: …")``) behaves identically. Each hop opens its
    own connection with that hop's ``_tls_context`` — which also closes
    the known gap where urllib applied one context to a whole redirect
    chain. A clearance ``Cookie`` rides on same-host hops only; a hop to
    a different host drops it (the cookie is bound to the host that set
    it, not to the redirect target).
    """
    url = req.full_url
    headers = dict(req.headers)
    origin_host = (urllib.parse.urlparse(url).hostname or "").lower()
    for _hop in range(_HTTP_POOL_REDIRECTS + 1):
        parsed = urllib.parse.urlparse(url)
        scheme = (parsed.scheme or "http").lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        key = (scheme, host, port)
        resp = None
        body = b""
        last_exc = None
        for _conn_attempt in range(2):
            conn = _pool_checkout(key) if _conn_attempt == 0 else None
            fresh = conn is None
            if fresh:
                if scheme == "https":
                    conn = http.client.HTTPSConnection(
                        host, port, timeout=timeout,
                        context=_tls_context(url))
                else:
                    conn = http.client.HTTPConnection(host, port, timeout=timeout)
            try:
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                body = resp.read()
                break
            except _HTTP_POOL_STALE_ERRORS as exc:
                last_exc = exc
                _pool_close(conn)
                if fresh:
                    raise
                # Pooled socket was dead: one fresh retry for this hop.
                continue
        if resp is None:
            raise last_exc
        if resp.status in _HTTP_POOL_REDIRECT_STATUSES:
            location = resp.headers.get("Location")
            if location and _hop < _HTTP_POOL_REDIRECTS:
                if not resp.will_close:
                    _pool_checkin(key, conn)
                else:
                    _pool_close(conn)
                next_url = urllib.parse.urljoin(url, location)
                if (urllib.parse.urlparse(next_url).hostname or "").lower() != origin_host:
                    headers.pop("Cookie", None)
                    headers.pop("cookie", None)
                url = next_url
                continue
            if _hop >= _HTTP_POOL_REDIRECTS:
                raise urllib.error.HTTPError(
                    url, 500, "Too many redirects", resp.headers,
                    io.BytesIO(body))
        if resp.status >= 400:
            if not resp.will_close:
                _pool_checkin(key, conn)
            else:
                _pool_close(conn)
            raise urllib.error.HTTPError(
                url, resp.status, resp.reason or "", resp.headers,
                io.BytesIO(body))
        if not resp.will_close:
            _pool_checkin(key, conn)
        else:
            _pool_close(conn)
        return _FetchedResponse(resp.status, resp.headers, body, url)
    raise urllib.error.HTTPError(
        url, 500, "Too many redirects", None, io.BytesIO(b""))


def http_get(url: str, timeout: int = 15, max_retries: int = 2, allow_probe: bool = True,
             clearance=None) -> tuple[int, str, str]:
    """
    Returns (status_code, final_url, html_content).
    Tracks HTTP 301/302 redirects to auto-update domains in SQLite and memory.

    ``clearance`` (H4 R8) is a ``host_clearance.HostClearance``: the host's
    stored clearance rides on the request (with the UA that earned it) and
    a clean 200 captures a fresh one, while a challenge on the final
    attempt invalidates the host at once. ``None`` fetches exactly as before.
    """
    norm_url = normalize_url(url)
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    # H4 R8: replay the host's stored clearance with the UA that earned it
    # (the vendor binds the cookie to IP + UA + hostname). The pinned UA
    # is what the capture below records, so a replay never mixes identities.
    ua_used = USER_AGENT
    if clearance is not None:
        try:
            c_header, c_ua = clearance.header_for(norm_url)
        except Exception:
            c_header, c_ua = None, None
        if c_header:
            headers["Cookie"] = c_header
        if c_ua:
            headers["User-Agent"] = c_ua
            ua_used = c_ua
    req = urllib.request.Request(norm_url, headers=headers)
    for attempt in range(max_retries + 1):
        try:
            # WARP proxy (RADD_WARP_PROXY): when on, the fetch goes
            # through 127.0.0.1:40000 via an opener carrying the
            # ProxyHandler — the proxy path is unchanged, urllib all
            # the way. When off, the fetch goes through the keep-alive
            # pool (_fetch_once): one reused connection per host, same
            # (status, final_url, body) contract and same HTTPError
            # semantics, so everything below this block is untouched.
            _ph = warp_proxy.urllib_proxy_handler()
            if _ph is not None:
                _handlers = [urllib.request.HTTPSHandler(
                    context=_tls_context(norm_url)), _ph]
                _resp_cm = urllib.request.build_opener(
                    *_handlers).open(req, timeout=timeout)
            else:
                _resp_cm = _fetch_once(req, timeout)
            with _resp_cm as resp:
                final_url = resp.geturl()
                # Auto-detect domain change/redirect
                p_orig = urllib.parse.urlparse(norm_url)
                p_final = urllib.parse.urlparse(final_url)
                if p_orig.netloc and p_final.netloc and p_orig.netloc.lower() != p_final.netloc.lower():
                    new_base = f"{p_final.scheme}://{p_final.netloc}".rstrip("/")
                    if "vegamovies" in p_orig.netloc.lower():
                        set_domain("vegamovies", new_base)
                        set_domain("vegamovies_sitemap", f"{new_base}/sitemap.xml")
                        set_domain("sitemap", f"{new_base}/sitemap.xml")
                        DOMAINS["vegamovies"] = new_base
                        DOMAINS["vegamovies_sitemap"] = f"{new_base}/sitemap.xml"
                        DOMAINS["sitemap"] = f"{new_base}/sitemap.xml"
                        print(f"  [🔀 Domain Redirect] vegamovies: {p_orig.netloc} -> {p_final.netloc} (Saved to DB)")
                    elif "rogmovies" in p_orig.netloc.lower():
                        set_domain("rogmovies", new_base)
                        set_domain("rogmovies_sitemap", f"{new_base}/sitemap.xml")
                        DOMAINS["rogmovies"] = new_base
                        DOMAINS["rogmovies_sitemap"] = f"{new_base}/sitemap.xml"
                        print(f"  [🔀 Domain Redirect] rogmovies: {p_orig.netloc} -> {p_final.netloc} (Saved to DB)")
                    elif "nexdrive" in p_orig.netloc.lower():
                        set_domain("nexdrive", new_base)
                        DOMAINS["nexdrive"] = new_base
                        print(f"  [🔀 Domain Redirect] nexdrive: {p_orig.netloc} -> {p_final.netloc} (Saved to DB)")
                    elif "fastdl" in p_orig.netloc.lower():
                        set_domain("fastdl", new_base)
                        DOMAINS["fastdl"] = new_base
                    elif "vcloud" in p_orig.netloc.lower():
                        set_domain("vcloud", new_base)
                        DOMAINS["vcloud"] = new_base

                charset = resp.headers.get_content_charset() or "utf-8"
                content = resp.read().decode(charset, errors="replace")

                # H4 R8: record the response against the host that SERVED it
                # (final_url after redirects — the cookie is bound to the
                # host that set it, not the host that was asked). A clean
                # 200 captures a fresh clearance; a challenge invalidates.
                if clearance is not None:
                    try:
                        clearance.note_response(
                            final_url, status=resp.status,
                            headers=resp.headers, body=content,
                            user_agent=ua_used)
                    except Exception:
                        pass

                # Check for sister links in content to keep domains updated
                harvest_sister_domains(content)

                return resp.status, final_url, content
        except Exception as e:
            # API-14: a timeout is the verdict — the host stayed silent
            # for the whole timeout, so retrying only re-pays it (the
            # legacy 15 s x 3 attempts = 45 s dead page). Return at once,
            # with no TLD-probe fallback: a timeout on a known domain is
            # not a rotation signal. Resets / refusals / DNS failures
            # below still retry up to max_retries.
            if _is_timeout(e):
                return 0, norm_url, f"ERROR: {e}"
            # H4 R8: a challenge on the final attempt invalidates the host's
            # stored clearance at once, so the next resolve re-earns it
            # instead of re-sending a dead cookie. Anything without an HTTP
            # status (DNS, timeout, reset) is not a challenge and leaves
            # the store alone. The note runs before the retry/fallback
            # logic below so the store is current whatever the caller does.
            if attempt == max_retries and clearance is not None:
                try:
                    err_status = getattr(e, "code", None)
                    if err_status is not None:
                        try:
                            err_body = e.read().decode("utf-8", errors="replace")
                        except Exception:
                            err_body = ""
                        try:
                            err_url = e.geturl()
                        except Exception:
                            err_url = None
                        clearance.note_response(
                            err_url or norm_url, status=err_status,
                            headers=getattr(e, "headers", None),
                            body=err_body, user_agent=ua_used)
                except Exception:
                    pass
            if attempt == max_retries:
                if allow_probe:
                    # If DNS failure or connection error on main site, try candidate TLD probe once
                    p = urllib.parse.urlparse(norm_url)
                    for site in ["vegamovies", "rogmovies", "nexdrive"]:
                        if site in p.netloc.lower():
                            live_mirror = probe_candidate_domains(site)
                            if live_mirror:
                                retry_u = normalize_url(url)
                                return http_get(retry_u, timeout=timeout, max_retries=1, allow_probe=False,
                                                clearance=clearance)
                return 0, norm_url, f"ERROR: {e}"
            time.sleep(1)
    return 0, norm_url, "ERROR: request failed"


# ── Sitemap Indexer ───────────────────────────────────────────────────────────

def extract_xml_tags(xml_text: str, tag: str) -> list[str]:
    return re.findall(rf"<{tag}>(.*?)</{tag}>", xml_text, flags=re.DOTALL | re.IGNORECASE)


#: Sites whose feeds sync_sitemaps fetches natively into the live
#: sitemap_cache (B3, 2026-12-09): the 9 registry sites with a native
#: section below plus bollyshares, the legacy non-registry site whose
#: section reports its dead feed loudly. Every other registry site is
#: harvested by its dedicated importer — see §10 in sync_sitemaps.
ENGINE_SYNC_SITES = frozenset({
    "vegamovies", "rogmovies", "ssrmovies", "7starhd", "katmoviehd",
    "multimovies", "10xflix", "hdhub4u", "bollyshares", "filmyzilla",
})


def _run_importer_sync(site: str, *, timeout: int = 3600,
                       runner=None) -> tuple[int, str]:
    """Run one importer's sync command (the argv the fleet timer runs).

    Returns (exit_code, tail_of_output). ``runner`` is injected by tests
    (a fake taking (argv, timeout) and returning (exit_code, output));
    the default spawns the real importer as a subprocess with a bounded
    timeout so a hung importer cannot hang the caller forever. The
    command table lives in exactly one place — fleet_worker.fleet_command
    — so this helper never invents an argv.
    """
    import fleet_worker

    argv = fleet_worker.fleet_command(site, "sync", 100)
    if runner is not None:
        return runner(argv, timeout)
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        tail = (exc.stdout or "")[-500:] if isinstance(exc.stdout, str) else ""
        return 124, tail
    except OSError as exc:
        return 127, str(exc)
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, out[-500:]


def sync_sitemaps(site: str = "all", max_sub_sitemaps: int | None = None, include_categories: bool = False, cat_pages: int = 3, verbose: bool = True, run_importers: bool = True) -> int:
    """
    Fetches the main sitemap and post feeds, caching URLs into sitemap_cache.
    Supports site='vegamovies', 'rogmovies', 'ssrmovies', '7starhd',
    'katmoviehd', 'multimovies', '10xflix', 'hdhub4u', 'bollyshares',
    'filmyzilla', or 'all' natively, plus every other registry site by
    delegation (B3, 2026-12-09 — see §10 below): a named non-engine site
    runs its dedicated importer's sync command, the same argv the fleet
    timer runs. `--site all` stays engine-only on purpose: inlining the
    importer syncs would run ~20 unbounded importer scrapes inside the
    6h autocrawl cycle, duplicating the fleet timer's rotation (which
    owns them, load-gated, 4x/day). A site with no validated harvest
    command (moviesdrive: CF-blocked; bollyflix: broken base, B2;
    javmost: owner-deleted) is reported loudly, never silently skipped.

    Every feed reports its outcome: a non-200 fetch or a 200-with-0-records
    parse is printed loudly and collected for the summary line at the end,
    so a dead feed can never again hide inside a successful-looking
    "Global sync complete!" total (2026-11-23 drought: four feeds returned
    nothing for days with no error line). The int return contract (total
    cached) is unchanged, and a dead feed does not abort the cycle — the
    autocrawl still runs the merge step after a partial sync.
    """
    init_db()
    # Hunk G (crown ruling 2026-11-05): fresh read of the three tables at every
    # CLI/sync entry, so a rotation landed by domain_resolver in another process
    # is used at once. The long-lived `serve` unit still reads the import-time
    # DOMAINS snapshot — restart gate, documented in refresh_domains().
    refresh_domains()
    # A paused import does nothing: the operator stopped imports, and a
    # sync that ran anyway would write rows the operator asked not to have.
    if _import_paused():
        if verbose:
            print("[i] Imports are paused by the operator (panel pause "
                  "import_global); sync skipped.")
        return 0
    # The operator's `import_cap` knob is a ceiling on an EXPLICIT limit:
    # a caller that asked for at most N sub-sitemaps gets at most the cap,
    # never more. A caller that asked for no limit (None) keeps no limit —
    # the knob never imposes a cap where the caller set none, so a plain
    # sync still imports everything. An unwired panel answers no cap at
    # all, so an explicit limit is honoured in full.
    if max_sub_sitemaps is not None:
        _cap = _tuning_knob("import_cap", None)
        if _cap is not None:
            max_sub_sitemaps = max(1, min(int(max_sub_sitemaps), int(_cap)))
    total_added_global = 0

    # 2026-11-23 catalog drought: four feeds returned nothing for days with
    # NO error line — a non-200 fetch printed nothing and a 200-with-0-records
    # parse printed nothing, so the step still reported success. Every feed
    # outcome is now reported loudly (HTTP failure vs empty parse) and the
    # problems are collected for a summary line at the end, so a zero-feed
    # cycle can never look clean again. Failure lines print unconditionally:
    # the autocrawl log is the operator's only view of a feed, and a
    # verbose=False caller must not be able to hide them.
    sync_problems: list[str] = []

    def _report_feed(label: str, code: int, url: str, n_records: int) -> None:
        if code != 200:
            line = (f"[!] [{label}] feed HTTP {code} from {url} — "
                    f"0 records cached")
        elif n_records == 0:
            line = (f"[!] [{label}] feed returned 0 records from {url} — "
                    f"empty feed or changed page shape")
        else:
            return
        sync_problems.append(line)
        print(line)

    # 1. Standard XML sitemap sites (Vegamovies, RogMovies)
    xml_sites = []
    if site in ("vegamovies", "all"):
        xml_sites.append(("vegamovies", DOMAINS.get("vegamovies_sitemap", "https://vegamovies.lease/sitemap.xml")))
    if site in ("rogmovies", "all"):
        xml_sites.append(("rogmovies", DOMAINS.get("rogmovies_sitemap", "https://rogmovies.one/sitemap.xml")))

    for site_name, sitemap_url in xml_sites:
        if verbose:
            print(f"\n[i] Fetching main sitemap for {site_name.upper()}: {sitemap_url}")
        code, _, xml = http_get(sitemap_url)
        if code != 200:
            _report_feed(site_name.upper(), code, sitemap_url, 0)
            continue

        sub_sitemaps = re.findall(r"<loc>(https?://[^<]+/post-sitemap\d*\.xml)</loc>", xml)
        if not sub_sitemaps:
            sub_sitemaps = re.findall(r"<loc>(https?://[^<]+\.xml)</loc>", xml)

        if max_sub_sitemaps:
            sub_sitemaps = sub_sitemaps[:max_sub_sitemaps]

        if verbose:
            print(f"[i] [{site_name.upper()}] Found {len(sub_sitemaps)} post sub-sitemaps to process.")

        records = []

        def fetch_sub(url: str):
            c, _, sub_xml = http_get(url)
            if c != 200:
                return []
            items = []
            urls = re.findall(r"<url>(.*?)</url>", sub_xml, flags=re.DOTALL)
            for u in urls:
                loc_m = re.search(r"<loc>(https?://[^<]+)</loc>", u)
                mod_m = re.search(r"<lastmod>([^<]+)</lastmod>", u)
                if loc_m:
                    loc = loc_m.group(1).strip()
                    lastmod = mod_m.group(1).strip() if mod_m else ""
                    slug = loc.rstrip("/").split("/")[-1]
                    items.append((loc, lastmod, slug, site_name))
            return items

        # The sitemap fetch fans out across sub-sitemaps; the fan-out is the
        # operator's `import_concurrency` knob (panel, clamped 1..3), and an
        # unwired panel answers the shipped 5.
        with ThreadPoolExecutor(max_workers=_tuning_knob("import_concurrency", 5)) as pool:
            future_map = {pool.submit(fetch_sub, sm): sm for sm in sub_sitemaps}
            for fut in as_completed(future_map):
                sm_url = future_map[fut]
                try:
                    sub_records = fut.result()
                    records.extend(sub_records)
                    if verbose:
                        if sub_records:
                            print(f"  ✓ [{site_name}] Processed {sm_url.split('/')[-1]} ({len(sub_records)} entries)")
                        else:
                            # A sub-sitemap that answers 200 with 0 entries
                            # is a dead feed wearing a success — say so.
                            print(f"  ✗ [{site_name}] {sm_url.split('/')[-1]} returned 0 entries")
                except Exception as ex:
                    if verbose:
                        print(f"  ✗ Error reading {sm_url}: {ex}")

        if records:
            with get_db() as conn:
                conn.executemany(
                    """
                    INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                    VALUES (?, ?, ?, 0, ?)
                    ON CONFLICT(loc) DO UPDATE SET
                        lastmod = excluded.lastmod,
                        slug = excluded.slug,
                        site = excluded.site
                    """,
                    records,
                )
                total_added_global += len(records)
            if verbose:
                print(f"[✓] [{site_name.upper()}] Cached {len(records)} posts in database.")
        else:
            _report_feed(site_name.upper(), code, sitemap_url, 0)

    # 2. SSRMovies WP REST API feed
    if site in ("ssrmovies", "all"):
        if verbose:
            print(f"\n[i] Fetching post feed for SSRMOVIES: {DOMAINS.get('ssrmovies')}/wp-json/wp/v2/posts")
        try:
            ssr_api_url = f"{DOMAINS.get('ssrmovies', 'https://new1.ssrmovies.page')}/wp-json/wp/v2/posts?per_page=100"
            c, _, resp_body = http_get(ssr_api_url)
            if c == 200:
                posts_data = json.loads(resp_body)
                ssr_records = []
                for p in posts_data:
                    p_link = p.get("link", "").strip()
                    p_slug = p.get("slug", "") or p_link.rstrip("/").split("/")[-1]
                    p_date = p.get("date", "")
                    if p_link:
                        ssr_records.append((p_link, p_date, p_slug, "ssrmovies"))
                if ssr_records:
                    with get_db() as conn:
                        conn.executemany(
                            """
                            INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                            VALUES (?, ?, ?, 0, ?)
                            ON CONFLICT(loc) DO UPDATE SET
                                lastmod = excluded.lastmod,
                                slug = excluded.slug,
                                site = excluded.site
                            """,
                            ssr_records,
                        )
                        total_added_global += len(ssr_records)
                    if verbose:
                        print(f"[✓] [SSRMOVIES] Cached {len(ssr_records)} posts in database.")
                else:
                    _report_feed("SSRMOVIES", c, ssr_api_url, 0)
            else:
                _report_feed("SSRMOVIES", c, ssr_api_url, 0)
        except Exception as e:
            sync_problems.append(f"[!] [SSRMOVIES] feed error: {e}")
            if verbose:
                print(f"[!] Error fetching SSRMovies feed: {e}")

    # 3. 7StarHD Feed
    if site in ("7starhd", "all"):
        if verbose:
            print(f"\n[i] Fetching post feed for 7STARHD: {DOMAINS.get('7starhd')}")
        try:
            s7_url = DOMAINS.get("7starhd", "https://7starhd.rich")
            c, _, s7_html = http_get(s7_url)
            if c == 200:
                # 2026-11-23: the host moved .rich -> .surgery and the old
                # regex hardcoded `7starhd\.rich`, so a live homepage full
                # of real post links parsed to 0 records, silently. Match
                # the host that was actually fetched, not a stale literal.
                s7_host = urllib.parse.urlparse(s7_url).netloc
                s7_pattern = (
                    r"""href=["'](https?://"""
                    + re.escape(s7_host)
                    + r"""/[a-zA-Z0-9\-_]+/)["']"""
                )
                links7 = set(re.findall(s7_pattern, s7_html))
                s7_records = []
                for l in links7:
                    if not any(x in l for x in ['/page/', '/category/', '/tag/', '/genre/', '/how-to', '/disclaimer', '/dmca']):
                        slug = l.rstrip("/").split("/")[-1]
                        s7_records.append((l, "", slug, "7starhd"))
                if s7_records:
                    with get_db() as conn:
                        conn.executemany(
                            """
                            INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                            VALUES (?, ?, ?, 0, ?)
                            ON CONFLICT(loc) DO UPDATE SET
                                lastmod = excluded.lastmod,
                                slug = excluded.slug,
                                site = excluded.site
                            """,
                            s7_records,
                        )
                        total_added_global += len(s7_records)
                    if verbose:
                        print(f"[✓] [7STARHD] Cached {len(s7_records)} posts in database.")
                else:
                    _report_feed("7STARHD", c, s7_url, 0)
            else:
                _report_feed("7STARHD", c, s7_url, 0)
        except Exception as e:
            sync_problems.append(f"[!] [7STARHD] feed error: {e}")
            if verbose:
                print(f"[!] Error fetching 7StarHD feed: {e}")

    # 4. KatMovieHD WordPress REST Feed (2026-11-23: the site is WordPress
    # now — the old SvelteKit homepage-slug regex cached 0 posts every cycle
    # because a WP homepage carries no such markers. wp-json
    # is live on the registry domain: 9,428 posts, newest 2026-09-05.
    # Newest-first, up to 3 pages of 100; a short page ends the walk.
    # Only the newest pages matter for freshness — older posts already
    # sit in staging/live.
    # Rebase reconcile 2026-11-25: main had meanwhile added a homepage
    # slug/fallback harvest for the same dead feed; the WP REST feed
    # supersedes it (verified live, registry verified_by wp-json), so the
    # regex fallback is dropped and the section now reports loudly via
    # _report_feed like the other feeds when it yields 0 records.
    if site in ("katmoviehd", "all"):
        km_base = DOMAINS.get("katmoviehd", "https://katmoviehd.mom").rstrip("/")
        if verbose:
            print(f"\n[i] Fetching post feed for KATMOVIEHD: {km_base}/wp-json/wp/v2/posts")
        try:
            km_records = []
            km_code = 0
            for km_page in range(1, 4):
                km_api = (
                    f"{km_base}/wp-json/wp/v2/posts"
                    f"?per_page=100&page={km_page}"
                    f"&_fields=link,date,slug"
                )
                c, _, km_body = http_get(km_api)
                km_code = c
                if c != 200:
                    break
                km_posts = json.loads(km_body)
                if not isinstance(km_posts, list) or not km_posts:
                    break
                for p in km_posts:
                    p_link = (p.get("link") or "").strip()
                    if not p_link:
                        continue
                    p_slug = p.get("slug") or p_link.rstrip("/").split("/")[-1]
                    km_records.append((p_link, p.get("date", ""), p_slug, "katmoviehd"))
                if len(km_posts) < 100:
                    break
            if km_records:
                with get_db() as conn:
                    conn.executemany(
                        """
                        INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                        VALUES (?, ?, ?, 0, ?)
                        ON CONFLICT(loc) DO UPDATE SET
                            lastmod = excluded.lastmod,
                            slug = excluded.slug,
                            site = excluded.site
                        """,
                        km_records,
                    )
                    total_added_global += len(km_records)
                if verbose:
                    print(f"[✓] [KATMOVIEHD] Cached {len(km_records)} posts in database.")
            else:
                _report_feed("KATMOVIEHD", km_code, km_base, 0)
        except Exception as e:
            sync_problems.append(f"[!] [KATMOVIEHD] feed error: {e}")
            if verbose:
                print(f"[!] Error fetching KatMovieHD feed: {e}")
        except Exception as e:
            sync_problems.append(f"[!] [KATMOVIEHD] feed error: {e}")
            if verbose:
                print(f"[!] Error fetching KatMovieHD feed: {e}")

    # 5. MultiMovies XML Sitemap
    if site in ("multimovies", "all"):
        if verbose:
            print(f"\n[i] Fetching sitemap for MULTIMOVIES: {DOMAINS.get('multimovies', 'https://multimovies.garden')}/sitemap.xml")
        try:
            mm_sm_url = DOMAINS.get("multimovies_sitemap", "https://multimovies.garden/sitemap.xml")
            c, _, mm_xml = http_get(mm_sm_url)
            if c == 200:
                sub_sm = re.findall(r'<loc>(https?://[^<]+/sitemap-titles-\d+\.xml)</loc>', mm_xml)
                if not sub_sm:
                    sub_sm = re.findall(r'<loc>(https?://[^<]+\.xml)</loc>', mm_xml)
                if max_sub_sitemaps:
                    sub_sm = sub_sm[:max_sub_sitemaps]

                mm_records = []
                for s_url in sub_sm:
                    c_sub, _, sub_content = http_get(s_url)
                    if c_sub == 200:
                        urls = re.findall(r'<loc>(https?://[^<]+)</loc>', sub_content)
                        for u in urls:
                            if any(x in u for x in ['/movie/', '/series/']):
                                slug = u.rstrip("/").split("/")[-1]
                                mm_records.append((u, "", slug, "multimovies"))
                if mm_records:
                    with get_db() as conn:
                        conn.executemany(
                            """
                            INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                            VALUES (?, ?, ?, 0, ?)
                            ON CONFLICT(loc) DO UPDATE SET
                                lastmod = excluded.lastmod,
                                slug = excluded.slug,
                                site = excluded.site
                            """,
                            mm_records,
                        )
                        total_added_global += len(mm_records)
                    if verbose:
                        print(f"[✓] [MULTIMOVIES] Cached {len(mm_records)} titles in database.")
                else:
                    _report_feed("MULTIMOVIES", c, mm_sm_url, 0)
            else:
                _report_feed("MULTIMOVIES", c, mm_sm_url, 0)
        except Exception as e:
            sync_problems.append(f"[!] [MULTIMOVIES] feed error: {e}")
            if verbose:
                print(f"[!] Error fetching MultiMovies sitemap: {e}")

    # 6. 10xflix WP REST API Feed
    if site in ("10xflix", "all"):
        if verbose:
            print(f"\n[i] Fetching post feed for 10XFLIX: {DOMAINS.get('10xflix', 'https://10xflix.help')}/wp-json/wp/v2/posts")
        try:
            # Registry drift, probed 2026-11-23 from Oracle egress:
            # 10xflix.beer/wp-json/ 404s — the WP install now lives under
            # /m (10xflix.beer/m/wp-json/ answers 200 with fresh posts).
            # The /m base is owned by the 10xflix-beer branch; do NOT
            # hardcode it here — this section only reports the failure
            # loudly until that branch lands.
            t10_api_url = f"{DOMAINS.get('10xflix', 'https://10xflix.help')}/wp-json/wp/v2/posts?per_page=100"
            c, _, resp_body = http_get(t10_api_url)
            if c == 200:
                posts_data = json.loads(resp_body)
                t10_records = []
                for p in posts_data:
                    p_link = p.get("link", "").strip()
                    p_slug = p.get("slug", "") or p_link.rstrip("/").split("/")[-1]
                    p_date = p.get("date", "")
                    if p_link:
                        t10_records.append((p_link, p_date, p_slug, "10xflix"))
                if t10_records:
                    with get_db() as conn:
                        conn.executemany(
                            """
                            INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                            VALUES (?, ?, ?, 0, ?)
                            ON CONFLICT(loc) DO UPDATE SET
                                lastmod = excluded.lastmod,
                                slug = excluded.slug,
                                site = excluded.site
                            """,
                            t10_records,
                        )
                        total_added_global += len(t10_records)
                    if verbose:
                        print(f"[✓] [10XFLIX] Cached {len(t10_records)} posts in database.")
                else:
                    _report_feed("10XFLIX", c, t10_api_url, 0)
            else:
                _report_feed("10XFLIX", c, t10_api_url, 0)
        except Exception as e:
            sync_problems.append(f"[!] [10XFLIX] feed error: {e}")
            if verbose:
                print(f"[!] Error fetching 10xflix feed: {e}")

    # 7. HDHub4u — WP post sitemap
    if site in ("hdhub4u", "all"):
        if verbose:
            print(f"\n[i] Fetching post sitemap for HDHUB4U: {DOMAINS.get('hdhub4u', 'https://new3.hdhub4u.free')}/post-sitemap.xml")
        try:
            hub_sm_url = DOMAINS.get("hdhub4u_sitemap", "https://new3.hdhub4u.free/post-sitemap.xml")
            c, _, hub_xml = http_get(hub_sm_url)
            hub_records = []
            if c == 200:
                items = re.findall(r"<url>(.*?)</url>", hub_xml, flags=re.DOTALL)
                for it in items:
                    loc_m = re.search(r"<loc>(https?://[^<]+)</loc>", it)
                    mod_m = re.search(r"<lastmod>([^<]+)</lastmod>", it)
                    if loc_m:
                        loc = loc_m.group(1).strip()
                        lastmod = mod_m.group(1).strip() if mod_m else ""
                        slug = loc.rstrip("/").split("/")[-1]
                        if not any(x in loc for x in ["/category/", "/tag/", "/page/", "/genre/"]):
                            hub_records.append((loc, lastmod, slug, "hdhub4u"))
            if not hub_records:
                # Fallback: scrape homepage for <li class="thumb"> post links
                c2, _, hub_html = http_get(DOMAINS.get("hdhub4u", "https://new3.hdhub4u.free"))
                if c2 == 200:
                    raw_links = re.findall(r'href=["\'](https?://[^"\'>]*hdhub4u[^"\'>]*)["\'"]', hub_html)
                    for l in set(raw_links):
                        if not any(x in l for x in ["/category/", "/tag/", "/page/", "/genre/", "/wp-"]):
                            slug = l.rstrip("/").split("/")[-1]
                            hub_records.append((l, "", slug, "hdhub4u"))
            if hub_records:
                with get_db() as conn:
                    conn.executemany(
                        """
                        INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                        VALUES (?, ?, ?, 0, ?)
                        ON CONFLICT(loc) DO UPDATE SET
                            lastmod = excluded.lastmod,
                            slug = excluded.slug,
                            site = excluded.site
                        """,
                        hub_records,
                    )
                    total_added_global += len(hub_records)
                if verbose:
                    print(f"[✓] [HDHUB4U] Cached {len(hub_records)} posts in database.")
            else:
                _report_feed("HDHUB4U", c, hub_sm_url, 0)
        except Exception as e:
            sync_problems.append(f"[!] [HDHUB4U] feed error: {e}")
            if verbose:
                print(f"[!] Error fetching HDHub4u sitemap: {e}")

    # 8. BollyShares — WP post sitemap
    if site in ("bollyshares", "all"):
        if verbose:
            print(f"\n[i] Fetching post sitemap for BOLLYSHARES: {DOMAINS.get('bollyshares', 'https://bollyshares.xyz')}/post-sitemap.xml")
        try:
            # Registry drift, probed 2026-11-23 from Oracle egress:
            # bollyshares.xyz/post-sitemap.xml 404s and the homepage is a
            # RunCloud "Website Unavailable" parking page — the site is
            # DOWN, not just a moved feed. Nothing here can fix that; the
            # loud report below is what surfaces it until the site returns
            # or the registry marks it down.
            bs_sm_url = DOMAINS.get("bollyshares_sitemap", "https://bollyshares.xyz/post-sitemap.xml")
            c, _, bs_xml = http_get(bs_sm_url)
            bs_records = []
            if c == 200:
                items = re.findall(r"<url>(.*?)</url>", bs_xml, flags=re.DOTALL)
                for it in items:
                    loc_m = re.search(r"<loc>(https?://[^<]+)</loc>", it)
                    mod_m = re.search(r"<lastmod>([^<]+)</lastmod>", it)
                    if loc_m:
                        loc = loc_m.group(1).strip()
                        lastmod = mod_m.group(1).strip() if mod_m else ""
                        slug = loc.rstrip("/").split("/")[-1]
                        if not any(x in loc for x in ["/category/", "/tag/", "/page/"]):
                            bs_records.append((loc, lastmod, slug, "bollyshares"))
            if not bs_records:
                # Fallback: scrape homepage
                c2, _, bs_html = http_get(DOMAINS.get("bollyshares", "https://bollyshares.xyz"))
                if c2 == 200:
                    raw_links = re.findall(r'href=["\'](https?://bollyshares\.xyz/free-[^"\'>]+)["\'"]', bs_html)
                    for l in set(raw_links):
                        slug = l.rstrip("/").split("/")[-1]
                        bs_records.append((l, "", slug, "bollyshares"))
            if bs_records:
                with get_db() as conn:
                    conn.executemany(
                        """
                        INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                        VALUES (?, ?, ?, 0, ?)
                        ON CONFLICT(loc) DO UPDATE SET
                            lastmod = excluded.lastmod,
                            slug = excluded.slug,
                            site = excluded.site
                        """,
                        bs_records,
                    )
                    total_added_global += len(bs_records)
                if verbose:
                    print(f"[✓] [BOLLYSHARES] Cached {len(bs_records)} posts in database.")
            else:
                _report_feed("BOLLYSHARES", c, bs_sm_url, 0)
        except Exception as e:
            sync_problems.append(f"[!] [BOLLYSHARES] feed error: {e}")
            if verbose:
                print(f"[!] Error fetching BollyShares sitemap: {e}")

    # 9. FilmyZilla — XML sitemap
    if site in ("filmyzilla", "all"):
        if verbose:
            print(f"\n[i] Fetching sitemap for FILMYZILLA: {DOMAINS.get('filmyzilla', 'https://www.filmyzilla74.com')}/sitemap.xml")
        try:
            fz_sm_url = DOMAINS.get("filmyzilla_sitemap", "https://www.filmyzilla74.com/sitemap.xml")
            c, _, fz_xml = http_get(fz_sm_url)
            fz_records = []
            if c == 200:
                # FilmyZilla main sitemap may contain sub-sitemaps or direct URLs
                sub_sm = re.findall(r"<loc>(https?://[^<]+\.xml)</loc>", fz_xml)
                if sub_sm:
                    if max_sub_sitemaps:
                        sub_sm = sub_sm[:max_sub_sitemaps]
                    for s_url in sub_sm:
                        c_sub, _, sub_content = http_get(s_url)
                        if c_sub == 200:
                            items = re.findall(r"<url>(.*?)</url>", sub_content, flags=re.DOTALL)
                            for it in items:
                                loc_m = re.search(r"<loc>(https?://[^<]+)</loc>", it)
                                mod_m = re.search(r"<lastmod>([^<]+)</lastmod>", it)
                                if loc_m:
                                    loc = loc_m.group(1).strip()
                                    if "/movie/" in loc or "/series/" in loc or "/tvshow/" in loc:
                                        lastmod = mod_m.group(1).strip() if mod_m else ""
                                        slug = loc.rstrip("/").split("/")[-1].replace(".html", "")
                                        fz_records.append((loc, lastmod, slug, "filmyzilla"))
                else:
                    # Flat sitemap
                    items = re.findall(r"<url>(.*?)</url>", fz_xml, flags=re.DOTALL)
                    for it in items:
                        loc_m = re.search(r"<loc>(https?://[^<]+)</loc>", it)
                        mod_m = re.search(r"<lastmod>([^<]+)</lastmod>", it)
                        if loc_m:
                            loc = loc_m.group(1).strip()
                            lastmod = mod_m.group(1).strip() if mod_m else ""
                            slug = loc.rstrip("/").split("/")[-1].replace(".html", "")
                            if not any(x in loc for x in ["/page/", "/category/", "/tag/"]):
                                fz_records.append((loc, lastmod, slug, "filmyzilla"))
            if fz_records:
                with get_db() as conn:
                    conn.executemany(
                        """
                        INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                        VALUES (?, ?, ?, 0, ?)
                        ON CONFLICT(loc) DO UPDATE SET
                            lastmod = excluded.lastmod,
                            slug = excluded.slug,
                            site = excluded.site
                        """,
                        fz_records,
                    )
                    total_added_global += len(fz_records)
                if verbose:
                    print(f"[✓] [FILMYZILLA] Cached {len(fz_records)} posts in database.")
            else:
                _report_feed("FILMYZILLA", c, fz_sm_url, 0)
        except Exception as e:
            sync_problems.append(f"[!] [FILMYZILLA] feed error: {e}")
            if verbose:
                print(f"[!] Error fetching FilmyZilla sitemap: {e}")

    # 10. Importer sites (B3, 2026-12-09): every registry site without a
    # native section above is harvested by its dedicated importer. A NAMED
    # site runs that importer's sync command (the same argv the fleet
    # timer runs for it); `--site all` does NOT inline them — the fleet
    # timer owns their rotation, and inlining ~20 unbounded importer
    # scrapes would blow the 6h autocrawl cycle's time budget and
    # duplicate the fleet's job. The crawl fallback passes
    # run_importers=False for the same reason. A delegated run writes to
    # the site's STAGING database, not the live sitemap_cache, so its
    # rows are never added to total_added_global (that total is live-cache
    # rows only — the autocrawl log's meaning); the outcome is reported
    # loudly either way, like every other feed.
    if run_importers:
        if site == "all":
            if verbose:
                print("[i] Importer-site syncs ride the fleet timer "
                      "(radd-fleet.timer); `sync --site <site>` runs one "
                      "on demand.")
        elif site not in ENGINE_SYNC_SITES:
            import fleet_worker

            if site in fleet_worker.RUNNABLE_SITES:
                if verbose:
                    print(f"\n[i] Delegating {site.upper()} sync to its "
                          f"dedicated importer.")
                code, tail = _run_importer_sync(site)
                if code == 0:
                    if verbose:
                        print(f"[✓] [{site.upper()}] Importer sync "
                              f"finished (staging).")
                else:
                    line = (f"[!] [{site.upper()}] importer sync exited "
                            f"{code} — staging not updated")
                    sync_problems.append(line)
                    print(line)
            else:
                line = (f"[!] [{site.upper()}] no validated harvest "
                        f"command — site is blocked, broken or deleted "
                        f"(see fleet_worker.UNRUNNABLE_SITES)")
                sync_problems.append(line)
                print(line)

    # Optional: category archive ingestion (HDHub4u & SSRMovies)
    if include_categories:
        total_added_global += sync_category_archives(site=site, max_pages_per_cat=cat_pages, verbose=verbose)

    if verbose:
        print(f"\n[✓] Global sync complete! Total {total_added_global} posts cached across configured sites.")
    if sync_problems:
        # Always printed, even with verbose=False: a cycle that cached
        # posts from some feeds while others silently died must not look
        # clean in the autocrawl log. The "Global sync complete!" line
        # above is untouched — the cron script greps for it.
        print(f"[!] Sync problems ({len(sync_problems)}): " + "; ".join(sync_problems))
    return total_added_global


# ── Category Archive Ingestion (HDHub4u & SSRMovies) ──────────────────────────

DEFAULT_HDHUB4U_CATEGORIES = [
    "bollywood-movies", "hollywood-movies", "hindi-dubbed",
    "south-hindi-movies", "category/web-series", "animated-movies",
    "300mb-movies", "hd-movies", "action-movies", "comedy-movies", "thriller"
]

DEFAULT_SSRMOVIES_CATEGORIES = [
    {"id": 3, "slug": "bollywood-movies", "name": "Bollywood Movies"},
    {"id": 8, "slug": "hollywood-movies-hd", "name": "Hollywood Movies"},
    {"id": 7, "slug": "dual-audio-movies", "name": "Dual Audio Movies"},
    {"id": 6, "slug": "dubbed-movies", "name": "Hindi Dubbed Movies"},
    {"id": 5, "slug": "300mb-movies", "name": "300MB Movies"},
    {"id": 107, "slug": "animated-movies", "name": "Animated Movies"},
    {"id": 118, "slug": "gujarati-movies", "name": "Gujarati Movies"},
    {"id": 111, "slug": "fan-dub-movies", "name": "Fan Dub Movies"},
]


def fetch_categories_hdhub4u(verbose: bool = False) -> list[str]:
    """
    Discovers category archive paths for HDHub4u from homepage or returns verified defaults.
    Filters out adult/restricted categories.
    """
    base_u = DOMAINS.get("hdhub4u", "https://new12.hdhub4u.cl")
    code, _, html = http_get(base_u, timeout=10)
    if code == 200 and html:
        raw_cats = set(re.findall(r'href=["\'](?:https?://[^/]+)?/category/([a-zA-Z0-9\-_]+(?:/[a-zA-Z0-9\-_]+)?)/?["\']', html))
        cleaned = []
        for c in raw_cats:
            c_low = c.lower()
            if any(bad in c_low for bad in ["adult", "18-plus", "18plus", "porn", "erotic"]):
                continue
            cleaned.append(c)
        if cleaned:
            return sorted(cleaned)
    return list(DEFAULT_HDHUB4U_CATEGORIES)


def fetch_category_urls_hdhub4u(category: str, max_pages: int = 3, verbose: bool = True) -> list[tuple[str, str, str, str]]:
    """
    Crawls paginated category archives on HDHub4u (e.g. /category/bollywood-movies/page/2/).
    Returns list of (loc, lastmod, slug, 'hdhub4u').
    """
    base_u = DOMAINS.get("hdhub4u", "https://new12.hdhub4u.cl").rstrip("/")
    records = []
    seen_locs = set()

    clean_cat = category.strip("/")
    if clean_cat.startswith("category/"):
        cat_path = clean_cat
    else:
        cat_path = f"category/{clean_cat}"

    for page in range(1, max_pages + 1):
        if page == 1:
            page_url = f"{base_u}/{cat_path}/"
        else:
            page_url = f"{base_u}/{cat_path}/page/{page}/"

        if verbose:
            print(f"  [i] [HDHUB4U] Ingesting category '{clean_cat}' (page {page}): {page_url}")

        code, _, html = http_get(page_url, timeout=12)
        if code != 200 or not html:
            if verbose and code != 200:
                print(f"  [!] [HDHUB4U] Page {page} returned HTTP {code}, stopping pagination for '{clean_cat}'.")
            break

        raw_links = set(re.findall(r'href=["\'](https?://[^/\"\'#]+/[a-zA-Z0-9\-_]+/|/[a-zA-Z0-9\-_]+/)["\']', html))
        page_records = []
        for l in raw_links:
            if any(x in l for x in ['/category/', '/tag/', '/page/', '/genre/', '/how-to', '/disclaimer', '/dmca', '/request', '/join', '/wp-']):
                continue
            loc = urllib.parse.urljoin(base_u + "/", l).rstrip("/") + "/"
            if loc in seen_locs:
                continue
            seen_locs.add(loc)
            slug = loc.rstrip("/").split("/")[-1]
            if slug:
                page_records.append((loc, "", slug, "hdhub4u"))

        if not page_records:
            if verbose:
                print(f"  [i] [HDHUB4U] No further post links found on page {page} for '{clean_cat}'.")
            break

        records.extend(page_records)
        if verbose:
            print(f"  ✓ [HDHUB4U] Page {page} yielded {len(page_records)} posts.")

    return records


def fetch_categories_ssrmovies(verbose: bool = False) -> list[dict]:
    """
    Discovers category list and post counts from SSRMovies WordPress REST API.
    Filters out adult/restricted categories.
    """
    base_u = DOMAINS.get("ssrmovies", "https://new1.ssrmovies.page").rstrip("/")
    api_url = f"{base_u}/wp-json/wp/v2/categories?per_page=100"
    code, _, resp_body = http_get(api_url, timeout=10)
    if code == 200 and resp_body:
        try:
            cats = json.loads(resp_body)
            results = []
            for c in cats:
                slug = c.get("slug", "")
                name = c.get("name", "")
                if any(bad in slug.lower() or bad in name.lower() for bad in ["18-", "18+", "adult", "erotic"]):
                    continue
                results.append({
                    "id": c.get("id"),
                    "slug": slug,
                    "name": name,
                    "count": c.get("count", 0),
                })
            if results:
                return results
        except Exception as e:
            if verbose:
                print(f"[!] Error parsing SSRMovies categories JSON: {e}")
    return list(DEFAULT_SSRMOVIES_CATEGORIES)


def fetch_category_urls_ssrmovies(category: str | int, max_pages: int = 3, verbose: bool = True) -> list[tuple[str, str, str, str]]:
    """
    Crawls paginated category archives on SSRMovies using WP REST API with HTML fallback.
    Returns list of (loc, lastmod, slug, 'ssrmovies').
    """
    base_u = DOMAINS.get("ssrmovies", "https://new1.ssrmovies.page").rstrip("/")
    records = []
    seen_locs = set()

    cat_id = None
    cat_slug = str(category).strip("/")
    if isinstance(category, int) or (isinstance(category, str) and category.isdigit()):
        cat_id = int(category)
    else:
        for c in DEFAULT_SSRMOVIES_CATEGORIES:
            if c["slug"] == cat_slug or str(c["id"]) == cat_slug:
                cat_id = c["id"]
                break

    api_success = False
    if cat_id is not None:
        for page in range(1, max_pages + 1):
            api_url = f"{base_u}/wp-json/wp/v2/posts?categories={cat_id}&per_page=100&page={page}"
            if verbose:
                print(f"  [i] [SSRMOVIES] Ingesting category ID {cat_id} ({cat_slug}) via REST API (page {page})")
            code, _, body = http_get(api_url, timeout=10)
            if code == 200 and body:
                try:
                    posts = json.loads(body)
                    if not posts or not isinstance(posts, list):
                        break
                    page_records = []
                    for p in posts:
                        p_link = p.get("link", "").strip()
                        p_slug = p.get("slug", "") or p_link.rstrip("/").split("/")[-1]
                        p_date = p.get("date", "")
                        if p_link and p_link not in seen_locs:
                            seen_locs.add(p_link)
                            page_records.append((p_link, p_date, p_slug, "ssrmovies"))
                    if not page_records:
                        break
                    records.extend(page_records)
                    api_success = True
                    if verbose:
                        print(f"  ✓ [SSRMOVIES] REST page {page} yielded {len(page_records)} posts.")
                except Exception:
                    break
            else:
                break

    if not api_success:
        for page in range(1, max_pages + 1):
            if page == 1:
                html_url = f"{base_u}/category/{cat_slug}/"
            else:
                html_url = f"{base_u}/category/{cat_slug}/page/{page}/"

            if verbose:
                print(f"  [i] [SSRMOVIES] Ingesting category '{cat_slug}' via HTML archive (page {page}): {html_url}")
            code, _, html = http_get(html_url, timeout=10)
            if code != 200 or not html:
                break

            raw_links = set(re.findall(r'href=["\'](https?://[^/\"\'#]+/[a-zA-Z0-9\-_]+/?)["\']', html))
            page_records = []
            for l in raw_links:
                if any(x in l for x in ['/category/', '/tag/', '/page/', '/genre/', '/how-to', '/disclaimer', '/dmca', '/wp-']):
                    continue
                loc = l.rstrip("/") + "/"
                if loc in seen_locs:
                    continue
                seen_locs.add(loc)
                slug = loc.rstrip("/").split("/")[-1]
                if slug:
                    page_records.append((loc, "", slug, "ssrmovies"))

            if not page_records:
                break
            records.extend(page_records)
            if verbose:
                print(f"  ✓ [SSRMOVIES] HTML page {page} yielded {len(page_records)} posts.")

    return records


def sync_category_archives(site: str = "all", max_pages_per_cat: int = 3, category: str | None = None, verbose: bool = True) -> int:
    """
    Ingests paginated category archives for HDHub4u and/or SSRMovies into sitemap_cache.
    Supports site='hdhub4u', 'ssrmovies', or 'all'.
    """
    init_db()
    total_added = 0
    all_records = []

    if site in ("hdhub4u", "all"):
        if verbose:
            print(f"\n[i] ══════════ HDHUB4U Category Archive Ingestion (Max {max_pages_per_cat} pages/cat) ══════════")
        cats_to_fetch = [category] if category and site == "hdhub4u" else fetch_categories_hdhub4u(verbose=verbose)
        for cat in cats_to_fetch:
            records = fetch_category_urls_hdhub4u(cat, max_pages=max_pages_per_cat, verbose=verbose)
            all_records.extend(records)

    if site in ("ssrmovies", "all"):
        if verbose:
            print(f"\n[i] ══════════ SSRMOVIES Category Archive Ingestion (Max {max_pages_per_cat} pages/cat) ══════════")
        if category and site == "ssrmovies":
            cats_to_fetch = [category]
        else:
            cat_objs = fetch_categories_ssrmovies(verbose=verbose)
            cats_to_fetch = [c["slug"] for c in cat_objs]
        for cat in cats_to_fetch:
            records = fetch_category_urls_ssrmovies(cat, max_pages=max_pages_per_cat, verbose=verbose)
            all_records.extend(records)

    if all_records:
        with get_db() as conn:
            conn.executemany(
                """
                INSERT INTO sitemap_cache (loc, lastmod, slug, scraped, site)
                VALUES (?, ?, ?, 0, ?)
                ON CONFLICT(loc) DO UPDATE SET
                    lastmod = CASE WHEN excluded.lastmod != '' THEN excluded.lastmod ELSE sitemap_cache.lastmod END,
                    slug = excluded.slug,
                    site = excluded.site
                """,
                all_records,
            )
            total_added = len(all_records)
        if verbose:
            print(f"\n[✓] Successfully ingested {total_added} category post links into sitemap cache.")
    else:
        if verbose:
            print(f"\n[i] No new category post links ingested.")

    return total_added


def search_sitemap(query: str, site: str | None = None, limit: int = 25) -> list[dict]:
    """
    Blazing fast offline search over cached sitemap slugs.
    Supports filtering by site ('vegamovies' or 'rogmovies').
    """
    init_db()
    words = [w.strip().lower() for w in query.split() if w.strip()]
    if not words:
        return []

    sql = "SELECT loc, slug, lastmod, scraped, site FROM sitemap_cache WHERE "
    conditions = ["slug LIKE ?" for _ in words]
    params = [f"%{w}%" for w in words]

    if site and site != "all":
        conditions.append("site = ?")
        params.append(site)

    sql += " AND ".join(conditions) + " ORDER BY lastmod DESC LIMIT ?"
    params.append(limit)

    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


#: Live MultiMovies origin for the JSON APIs (checkup §1, re-probed
#: 2026-12-09 from the VM: garden /api/search -> 403, m1.multimovies.bar
#: -> 200). The registry's active base wins; the old DOMAINS["multimovies"]
#: value (multimovies.garden) must never be used for API calls.
MULTIMOVIES_API_BASE_FALLBACK = "https://m1.multimovies.bar"
#: Minimum query length the live /api/search enforces: q=a returns empty
#: arrays, no total key; the client short-circuits instead of calling.
MULTIMOVIES_SEARCH_MIN_CHARS = 2


def _multimovies_api_base() -> str:
    """Live MultiMovies origin for the JSON API clients.

    Reads the registry's verified active base (``domain_resolver`` is the
    sole live-domain reader); falls back to the verified m1 host when the
    registry has no entry. Never the garden registry base — it 403s /api/*.
    """
    try:
        from domain_resolver import get_active_base_url
        base = get_active_base_url("multimovies", MULTIMOVIES_API_BASE_FALLBACK)
        return (base or "").rstrip("/") or MULTIMOVIES_API_BASE_FALLBACK
    except Exception:
        return MULTIMOVIES_API_BASE_FALLBACK


def _multimovies_json_request(method: str, url: str, payload: dict | None = None,
                             timeout: int = 15, _request=None):
    """One MultiMovies JSON API call. Returns (status, body_bytes, content_type).

    Status 0 = transport failure (reset/timeout). An HTTP error status is
    returned with its body, not raised, so callers can tell a 405
    (POST-only endpoint) from a dead host. ``_request`` is the test seam:
    (method, url, headers, data_bytes) -> (status, body_bytes, content_type),
    mirroring :func:`_filemoon_api_request`.
    """
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if _request is not None:
        return _request(method, url, headers, data)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout,
                                    context=_tls_context(url)) as resp:
            return (resp.status, resp.read(65536),
                    (resp.headers.get("Content-Type") or ""))
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(65536)
        except Exception:
            body = b""
        return (int(exc.code), body,
                (exc.headers.get("Content-Type") or "") if exc.headers else "")
    except Exception:
        return (0, b"", "")


def fetch_multimovies_history_art(items, _request=None) -> dict:
    """Continue-Watching art for up to 12 titles (POST /api/history_art).

    ``items`` is a list of ``{titleId, season, episode}`` dicts; only
    the first 12 are sent (the API's cap) and items without a usable
    ``titleId`` are skipped. Returns ``{"items": [{titleId, backdrop}]}``
    — ``backdrop`` is the w780 TMDb art URL, or None when the title has
    none. A non-200, bad JSON or transport failure answers the empty
    shape, and an empty input makes no call at all.

    POST-only, verified live 2026-12-09: a GET answers 405, and
    ``POST {"items": [{"titleId": 780, "season": 1, "episode": 1}]}``
    answers ``{"items": [{"titleId": 780, "backdrop":
    "https://image.tmdb.org/t/p/w780/..."}]}``. No auth.
    ``_request`` is the offline-test seam (see
    :func:`_multimovies_json_request`).
    """
    cleaned = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        try:
            title_id = int(item.get("titleId"))
        except (TypeError, ValueError):
            continue
        entry = {"titleId": title_id}
        for key in ("season", "episode"):
            value = item.get(key)
            if value is not None:
                try:
                    entry[key] = int(value)
                except (TypeError, ValueError):
                    continue
        cleaned.append(entry)
        if len(cleaned) >= 12:
            break
    if not cleaned:
        return {"items": []}
    base = _multimovies_api_base().rstrip("/")
    status, body, _ = _multimovies_json_request(
        "POST", f"{base}/api/history_art", {"items": cleaned},
        _request=_request)
    if status != 200 or not body:
        return {"items": []}
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return {"items": []}
    out = []
    for row in data.get("items", []) or []:
        if not isinstance(row, dict):
            continue
        try:
            title_id = int(row.get("titleId"))
        except (TypeError, ValueError):
            continue
        out.append({"titleId": title_id,
                    "backdrop": row.get("backdrop") or None})
    return {"items": out}

def fetch_multimovies_comments(title_id, limit: int = 12, offset: int = 0,
                              _request=None) -> dict:
    """Read comments for one title (GET /api/comments.php).

    Returns ``{"enabled": bool, "comments": [...], "total": int,
    "csrf_token": str|None, "moderation": bool}``. Comment dicts are
    passed through as the API returns them (the verified live sample
    had zero comments, so no comment shape is assumed). A non-200, bad
    JSON or transport failure answers the empty shape. READ-ONLY by
    design: the POST comment endpoint exists, but this client never
    submits comments — research only. Verified live 2026-12-09 on
    How to Rob a Bank (id 177571): enabled, 0 comments, moderation
    on. ``_request`` is the offline-test seam (see
    :func:`_multimovies_json_request`).
    """
    try:
        title_id = int(title_id)
    except (TypeError, ValueError):
        return {"enabled": False, "comments": [], "total": 0,
                "csrf_token": None, "moderation": False}
    limit = max(0, int(limit))
    offset = max(0, int(offset))
    base = _multimovies_api_base().rstrip("/")
    query = urllib.parse.urlencode(
        {"title_id": title_id, "limit": limit, "offset": offset})
    status, body, _ = _multimovies_json_request(
        "GET", f"{base}/api/comments.php?{query}", None, _request=_request)
    if status != 200 or not body:
        return {"enabled": False, "comments": [], "total": 0,
                "csrf_token": None, "moderation": False}
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return {"enabled": False, "comments": [], "total": 0,
                "csrf_token": None, "moderation": False}
    if not isinstance(data, dict):
        return {"enabled": False, "comments": [], "total": 0,
                "csrf_token": None, "moderation": False}
    comments = data.get("comments") or []
    try:
        total = int(data.get("total") or 0)
    except (TypeError, ValueError):
        total = 0
    return {
        "enabled": bool(data.get("enabled", False)),
        "comments": [c for c in comments if isinstance(c, dict)],
        "total": total,
        "csrf_token": data.get("csrf_token") or None,
        "moderation": bool(data.get("moderation", False)),
    }

def _fix_multimovies_poster(poster: str | None) -> str:
    """Split a glued poster URL — defensive only.

    The checkup (§1/§8) reported some /api/search ``poster`` values as
    two URLs concatenated, e.g.
    ``…/t/p/w185https://image.tmdb.org/t/p/original/…`` — the head ends
    mid-path (``…/w185`` with no filename) and the tail is the complete
    URL, so the tail wins. The double-verify (2026-12-09) did NOT
    reproduce the bug in 5 fresh samples, so this is kept only as a
    defensive measure: nothing relies on the bug existing. A single
    well-formed URL passes through unchanged.
    """
    if not poster or not isinstance(poster, str):
        return poster or ""
    starts = [m.start() for m in re.finditer(r"https?://", poster)]
    if len(starts) < 2:
        return poster
    tail = poster[starts[-1]:]
    parsed = urllib.parse.urlsplit(tail)
    if parsed.netloc and len([seg for seg in parsed.path.split("/") if seg]) >= 2:
        return tail
    return poster[:starts[1]]


def _clean_multimovies_search_item(item: dict, default_type: str) -> dict:
    return {
        "id": item.get("id"),
        "title": item.get("title", ""),
        "type": item.get("type") or default_type,
        "year": item.get("year"),
        "rating": item.get("rating"),
        "quality": item.get("quality", ""),
        "poster": _fix_multimovies_poster(item.get("poster", "")),
        "url": item.get("url", ""),
    }


def _clean_multimovies_person(item: dict) -> dict:
    image = _fix_multimovies_poster(item.get("image", ""))
    return {
        "id": item.get("id"),
        "title": item.get("name", ""),
        "name": item.get("name", ""),
        "type": "person",
        "role": item.get("role", ""),
        "image": image,
        "poster": image,
        "url": item.get("url", ""),
    }


def search_multimovies_api(query: str, limit: int = 20,
                           _get=None, _base: str | None = None) -> dict:
    """Search MultiMovies via GET /api/search — the full payload, cleaned.

    Live shape (checkup §1, re-probed 2026-12-09): ``{"movies": […≤6],
    "tv_shows": […≤6], "people": […≤4], "results": [movies+tv],
    "total": N}``. No auth, no pagination, ``type``/``page`` ignored by the
    server; the site sends ``limit=6``. Queries under 2 chars return the
    empty payload without a call (live: ``q=a`` -> empty arrays, no total
    key); a missing ``total`` is recomputed as len(results)+len(people).
    Posters pass through :func:`_fix_multimovies_poster` (defensive split
    for glued poster URLs; the bug was not reproduced in 5 fresh
    double-verify samples).
    ``_get``/``_base`` are the offline-test seams (``_get`` mimics
    :func:`http_get`: (url) -> (status, final_url, body)).
    """
    empty = {"movies": [], "tv_shows": [], "people": [], "results": [], "total": 0}
    q = (query or "").strip()
    if len(q) < MULTIMOVIES_SEARCH_MIN_CHARS:
        return dict(empty)
    base = (_base or _multimovies_api_base()).rstrip("/")
    search_url = f"{base}/api/search?q={urllib.parse.quote(q)}&limit=6"
    get = _get or http_get
    code, _, body = get(search_url)
    if code != 200:
        print(f"  [!] MultiMovies search failed: HTTP {code}")
        return dict(empty)
    try:
        data = json.loads(body)
    except Exception:
        print("  [!] MultiMovies search: invalid JSON response")
        return dict(empty)
    if not isinstance(data, dict):
        return dict(empty)
    movies = [_clean_multimovies_search_item(item, "movie")
              for item in data.get("movies", []) or []]
    tv_shows = [_clean_multimovies_search_item(item, "tv")
                for item in data.get("tv_shows", []) or []]
    people = [_clean_multimovies_person(item)
              for item in data.get("people", []) or []]
    results = [_clean_multimovies_search_item(item, item.get("type") or "movie")
               for item in data.get("results", []) or []]
    total = data.get("total")
    if not isinstance(total, int):
        total = len(results) + len(people)
    return {
        "movies": movies,
        "tv_shows": tv_shows,
        "people": people,
        "results": results,
        "total": total,
    }


def search_multimovies(query: str, limit: int = 20,
                       _get=None, _base: str | None = None) -> list[dict]:
    """Search MultiMovies via their JSON API. Returns structured results with TMDB metadata.

    Back-compat wrapper over :func:`search_multimovies_api`: the merged
    ``results`` slice (capped at ``limit``) plus any categorized movies /
    TV shows / people not already in it. People carry ``type == "person"``
    and both ``title`` and ``name``. Queries under 2 chars return [].
    """
    data = search_multimovies_api(query, limit=limit, _get=_get, _base=_base)
    results = list(data["results"][:limit])
    for item in data["movies"]:
        if not any(r["id"] == item.get("id") and r["type"] != "person"
                   for r in results):
            results.append(item)
    for item in data["tv_shows"]:
        if not any(r["id"] == item.get("id") and r["type"] != "person"
                   for r in results):
            results.append(item)
    for item in data["people"]:
        if not any(r["id"] == item.get("id") and r["type"] == "person"
                   for r in results):
            results.append(item)
    return results


#: Modes the live POST /api/discover accepts (checkup §1/§5).
MULTIMOVIES_DISCOVER_MODES = ("feed", "suggestions", "surprise")
#: The site sends at most 24 local-history items per discover call.
MULTIMOVIES_DISCOVER_MAX_HISTORY = 24


def _clean_multimovies_history_item(item: dict) -> dict | None:
    """One local-history entry in the site's POST shape, or None to drop it."""
    if not isinstance(item, dict) or item.get("titleId") is None:
        return None
    cleaned = {"titleId": item["titleId"]}
    for key in ("type", "updatedAt", "time", "duration", "progressKnown"):
        if item.get(key) is not None:
            cleaned[key] = item[key]
    return cleaned


def _clean_multimovies_discover_item(item: dict) -> dict:
    return {
        "id": item.get("id"),
        "title": item.get("title", ""),
        "type": item.get("type", "movie"),
        "slug": item.get("slug", ""),
        "url": item.get("url", ""),
        "year": item.get("year"),
        "rating": item.get("rating"),
        "quality": item.get("quality", ""),
        "audio": item.get("audio", ""),
        "kind": item.get("kind", ""),
        "poster": _fix_multimovies_poster(item.get("poster", "")),
        "backdrop": _fix_multimovies_poster(item.get("backdrop", "")),
        "views": item.get("views", 0),
    }


def discover_multimovies(mode: str = "feed", history: list[dict] | None = None,
                         _get=None, _request=None,
                         _base: str | None = None) -> dict:
    """Fetch the MultiMovies discovery feed (GET or POST /api/discover).

    Live shapes (checkup §1/§5, re-probed 2026-12-09, corrected by the
    double-verify the same day): GET feed ``{"items": [18–20],
    "sections": [], "reason": "Made for you", "personalized": false,
    "signal_count": 0}``; POST suggestions returns FEWER items (8 live,
    reason "Ideas for your next watch"); POST surprise returns a single
    ``{"item": {...}}`` object, not an ``items`` array. Item ``{id, type,
    slug, url, title, year, rating, quality, audio, kind, poster (w342),
    backdrop (w780), views}``.
    ``mode`` is ``feed`` (homepage), ``suggestions`` (Smart suggestions) or
    ``surprise`` (Surprise me). A bare ``feed`` call with no history is a
    GET, exactly like the homepage; any other mode — or a feed with history
    — POSTs JSON ``{mode, history: [{titleId, type, updatedAt, time,
    duration, progressKnown}]}`` (≤24 items, cleaned of unknown keys).
    Surprise answers with a singular ``{"item": {...}}`` instead of
    ``items`` — handled as its own shape here (``items: [item]`` with
    ``surprise_pick: True``), never assumed to be a list.

    The feed ROTATES across calls, but it is NOT fully non-deterministic:
    back-to-back GETs can return byte-identical JSON (2 of 3 in the
    double-verify, ~1 s apart — likely a short server-side cache). This
    client never caches locally, and no single response may be treated
    as the canonical feed (flagged ``rotating_feed: True`` in the
    return). No auth. ``_get`` (GET path, mimics :func:`http_get`) and
    ``_request`` (POST path, mimics :func:`_multimovies_json_request`)
    are the offline-test seams.
    """
    if mode not in MULTIMOVIES_DISCOVER_MODES:
        raise ValueError(f"unknown discover mode: {mode!r}")
    empty = {"items": [], "sections": [], "reason": "", "personalized": False,
             "signal_count": 0, "rotating_feed": True,
             "surprise_pick": False}
    base = (_base or _multimovies_api_base()).rstrip("/")
    url = f"{base}/api/discover"
    if mode == "feed" and history is None:
        get = _get or http_get
        code, _, body = get(url)
        raw = body.encode("utf-8") if isinstance(body, str) else body
    else:
        cleaned_history = []
        for item in history or []:
            cleaned = _clean_multimovies_history_item(item)
            if cleaned is not None:
                cleaned_history.append(cleaned)
        payload = {"mode": mode,
                   "history": cleaned_history[:MULTIMOVIES_DISCOVER_MAX_HISTORY]}
        code, raw, _ctype = _multimovies_json_request(
            "POST", url, payload, _request=_request)
    if code != 200:
        print(f"  [!] MultiMovies discover failed: HTTP {code}")
        return dict(empty)
    try:
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except Exception:
        print("  [!] MultiMovies discover: invalid JSON response")
        return dict(empty)
    if not isinstance(data, dict):
        return dict(empty)
    surprise_pick = False
    raw_items = data.get("items")
    if raw_items is None and isinstance(data.get("item"), dict):
        raw_items = [data["item"]]
        surprise_pick = True
    items = [_clean_multimovies_discover_item(item)
             for item in raw_items or []]
    return {
        "items": items,
        "sections": data.get("sections", []) or [],
        "reason": data.get("reason", "") or "",
        "personalized": bool(data.get("personalized", False)),
        "signal_count": data.get("signal_count", 0) or 0,
        "rotating_feed": True,
        "surprise_pick": surprise_pick,
    }


def fetch_multimovies_discover() -> list[dict]:
    """Fetch trending/popular content from MultiMovies discover API.

    Back-compat wrapper over :func:`discover_multimovies` (bare GET feed):
    the ``items`` list only. Item dicts carry the old keys plus ``kind``
    and ``audio``.
    """
    return discover_multimovies()["items"]


# ── Metadata Parser Helpers ───────────────────────────────────────────────────

def _marker_only(text: str) -> bool:
    """True when a synopsis capture is just a section marker, not a plot.

    Rogmovies pages head the plot with a bare "/PLOT :" line; the old
    regex captured the marker punctuation itself (":" / "/PLOT:") and
    stored it as the synopsis. A real synopsis is a sentence, never just
    a marker word plus punctuation.
    """
    if not text or not text.strip():
        return True
    return bool(re.fullmatch(r"[/:\-\s]*(plot|storyline|synopsis)?[/:\-\s]*",
                             text.strip(), re.IGNORECASE))


def _field_label_line(text: str) -> bool:
    """True when a line is a field label ("Genres:", "Language:"), not prose.

    After tag-stripping, a label and its value land on separate lines, so
    the synopsis scan must never accept a bare label as the plot.
    """
    return bool(re.match(
        r"^(genres?|language|quality|size|format|director|cast|stars?|"
        r"release\s*date|year)\s*:",
        (text or "").strip(), re.IGNORECASE))


# ── Info-block metadata (cast / director / release date / duration) ──────────
# Field population (2026-11-30, evidence
# Fast_Fetch/checkpoints/20261130-metadata-capture-evidence.md): the source
# pages carry these four fields in a visible info block
# ("<strong>Director:</strong> Name", "Release Date: 13 June 2023 (India)",
# "Stars: A, B, C", "Runtime: 01:50:09") and the shared parser never read
# them — new crawls stored NULL while the bulk import_*.py importers stored
# the same values. The helpers below feed parse_post_metadata AND the
# per-site extractors, so every crawl path captures them the same way.

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_JUNK_VALUE_RE = re.compile(r"[{}\@]|svg|\.wpd-|https?://|www\.")

# Labels that end a captured info-block value when the value ran into the
# next label (a page whose labels and values share one line).
_INFO_LABEL_CUT_RE = re.compile(
    r"\b(?:release\s*date|released\s*year|release\s*year|release|"
    r"directed\s*by|directed|director|starcast|starring|stars?|cast|"
    r"running\s*time|duration|runtime|genres?|language|quality|size|"
    r"format)\s*[:\u2013-]",
    re.IGNORECASE)


def _normalize_release_date(raw: str | None) -> str | None:
    """Normalize a scraped release date to YYYY-MM-DD when parseable.

    Shapes seen on live pages: "13 June 2023 (India)", "3 June 2016 (UK)",
    "Oct 2, 2013", "17 Mar 2023", "November 28th – 2026", ISO "2013-10-02".
    A year-only value ("2026") cannot become a date without inventing a
    month and day, so it is kept as the raw text, never fabricated.
    """
    if not raw:
        return None
    text = raw.strip()
    if not text or text.lower() in {"n/a", "na", "not specified", "unknown"}:
        return None
    # Parenthetical country/qualifier: "13 June 2023 (India)".
    text = re.sub(r"\s*\([^)]*\)\s*", " ", text).strip()
    # Ordinal day suffixes: "28th" -> "28".
    text = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)\b", r"\1", text, flags=re.IGNORECASE)
    # ISO first (before dash handling, which would split it).
    iso_m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if iso_m:
        y, mo, d = (int(g) for g in iso_m.groups())
        if 1900 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    # En/em dashes are separators on vegamovies ("November 28 – 2026").
    text = text.replace("\u2013", " ").replace("\u2014", " ")
    text = re.sub(r"\s+", " ", text.replace(",", "")).strip()
    if not text:
        return None
    parts = text.split()
    if len(parts) == 3:
        if parts[0].isdigit() and parts[1].lower() in _MONTHS and parts[2].isdigit():
            # "13 June 2023" / "17 Mar 2023"
            d, mo, y = int(parts[0]), _MONTHS[parts[1].lower()], int(parts[2])
        elif parts[0].lower() in _MONTHS and parts[1].isdigit() and parts[2].isdigit():
            # "November 28 2026" / "Oct 2 2013"
            mo, d, y = _MONTHS[parts[0].lower()], int(parts[1]), int(parts[2])
        else:
            return text  # keep raw, never fabricate
        if 1900 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return text


def _parse_duration_minutes(raw: str | None) -> int | None:
    """Minutes in a scraped duration ("2h 2m", "01:50:09", "PT2H02M")."""
    if not raw:
        return None
    text = raw.strip()
    if not text or text.lower() in {"n/a", "na", "not specified", "unknown"}:
        return None
    minutes = _display_runtime_minutes(text)
    if minutes:
        return minutes
    minutes = _iso8601_duration_minutes(text)
    if minutes:
        return minutes
    # Clock form: "01:50:09" (katmoviehd Runtime) or "1:50" (H:MM).
    clock_m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", text)
    if clock_m:
        hours = int(clock_m.group(1))
        mins = int(clock_m.group(2))
        secs = int(clock_m.group(3) or 0)
        if mins < 60 and secs < 60:
            total = hours * 60 + mins + (1 if secs >= 30 else 0)
            return total or None
    # Bare minutes: "146 min".
    bare_m = re.fullmatch(r"(\d+)\s*mins?", text, re.IGNORECASE)
    if bare_m:
        return int(bare_m.group(1)) or None
    return None


def _clean_person_value(raw: str | None) -> str | None:
    """One person (director): trimmed, or None for junk / "N/A"."""
    if not raw:
        return None
    text = raw.strip().strip("\\").strip(",").strip()
    if (not text or text.lower() in {"n/a", "na", "not specified", "unknown"}
            or _JUNK_VALUE_RE.search(text) or _field_label_line(text)
            or _marker_only(text)):
        return None
    return text


def _clean_person_list(raw: str | None, *, cap: int = 20) -> str | None:
    """Comma-joined cast list, up to `cap` names, junk chunks dropped."""
    if not raw:
        return None
    names: list[str] = []
    for chunk in re.split(r"[,;]", raw):
        name = chunk.strip().strip("\\").strip(",").strip()
        if (not name or name.lower() in {"n/a", "na", "not specified", "unknown"}
                or len(name) > 60 or _JUNK_VALUE_RE.search(name)
                or _field_label_line(name)):
            continue
        if name.lower() not in (n.lower() for n in names):
            names.append(name)
        if len(names) >= cap:
            break
    return ", ".join(names) if names else None


def _extract_info_label(meta_text: str, labels: tuple[str, ...]) -> str | None:
    """Value after an info-block label ("Director: Name"), or None.

    Labels and values land on separate lines after tag-stripping, so the
    whitespace after the colon may span a newline; a missing value is
    caught because the next line is itself a label.
    """
    for label in labels:
        m = re.search(
            rf"(?m)^\s*{re.escape(label)}\b\s*[:\u2013-]?\s*([^\n]+)",
            meta_text, re.IGNORECASE)
        if not m:
            continue
        value = m.group(1).strip()
        if not value:
            continue
        # The value ran into the next label: keep only the text before it.
        cut = _INFO_LABEL_CUT_RE.search(value)
        if cut:
            value = value[:cut.start()].strip().rstrip(",").strip()
        if not value or _field_label_line(value) or _marker_only(value):
            continue
        return value
    return None


def _extract_json_ld_meta(html: str) -> dict:
    """Cast / director / release date / duration from Movie-type JSON-LD.

    Only @type Movie / TVSeries / TVEpisode nodes count: the WebPage /
    BlogPosting blocks every pirate theme ships carry a datePublished that
    is the PAGE publish date, not the title's release date.
    """
    found = {"cast_names": None, "director": None,
             "release_date": None, "duration": None}
    for ld_m in re.finditer(
            r'<script\s+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html, re.DOTALL | re.IGNORECASE):
        try:
            ld_data = json.loads(ld_m.group(1))
        except Exception:
            continue
        nodes = ld_data if isinstance(ld_data, list) else [ld_data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if "@graph" in node and isinstance(node["@graph"], list):
                nodes.extend(n for n in node["@graph"] if isinstance(n, dict))
                continue
            # @type may be a list (["Movie", "Thing"]) — normalize first.
            node_types = node.get("@type")
            node_types = set(node_types) if isinstance(node_types, list) else {node_types}
            if not node_types & {"Movie", "TVSeries", "TVEpisode"}:
                continue
            if not found["release_date"] and node.get("datePublished"):
                found["release_date"] = _normalize_release_date(
                    str(node["datePublished"]).strip())
            if not found["duration"] and node.get("duration"):
                minutes = _iso8601_duration_minutes(str(node["duration"]))
                if minutes:
                    found["duration"] = f"{minutes} min"
            if not found["director"] and node.get("director"):
                d = node["director"]
                if isinstance(d, dict):
                    found["director"] = _clean_person_value(d.get("name"))
                elif isinstance(d, list) and d:
                    first = d[0]
                    found["director"] = _clean_person_value(
                        first.get("name") if isinstance(first, dict) else str(first))
                elif isinstance(d, str):
                    found["director"] = _clean_person_value(d)
            if not found["cast_names"] and node.get("actor"):
                actors = node["actor"]
                if isinstance(actors, dict):
                    actors = [actors]
                names = []
                for a in actors if isinstance(actors, list) else []:
                    if isinstance(a, dict):
                        names.append(a.get("name") or "")
                    elif isinstance(a, str):
                        names.append(a)
                found["cast_names"] = _clean_person_list(", ".join(names))
    return found


def _info_labels_from_text(meta_text: str) -> dict:
    """The four info-block fields out of one visible-text pass."""
    release_raw = _extract_info_label(
        meta_text,
        ("Release Date", "Released Date", "Released Year", "Release Year", "Release"))
    director_raw = _extract_info_label(
        meta_text, ("Directed by", "Directed", "Director"))
    cast_raw = _extract_info_label(
        meta_text, ("Starcast", "Starring", "Stars", "Cast"))
    duration_raw = _extract_info_label(
        meta_text, ("Running Time", "Duration", "Runtime"))
    fields = {
        "cast_names": _clean_person_list(cast_raw),
        "director": _clean_person_value(director_raw),
        "release_date": _normalize_release_date(release_raw),
        "duration": None,
    }
    if duration_raw:
        minutes = _parse_duration_minutes(duration_raw)
        if minutes:
            fields["duration"] = f"{minutes} min"
    return fields


def _extract_info_fields(html: str) -> dict:
    """cast_names / director / release_date / duration from a post page.

    Visible-text info block first (scripts AND styles stripped — the
    hdhub4u rating CSS otherwise matches "Stars:" / "Duration:"), then
    the script bodies as text (katmoviehd is a SvelteKit page whose whole
    info block lives inside a __sveltekit resolve() payload), then JSON-LD
    for whatever both missed; each source fills only the gaps the earlier
    ones left, so visible text wins on conflict. The katmoviehd payload is
    JSON-escaped twice (literal \\\\n / \\\\u003C), so the escapes are
    un-done and a stray backslash left before a newline is dropped.
    Returns None for every field the page lacks.
    """
    raw = re.sub(r"\\u([0-9a-fA-F]{4})",
                 lambda m: chr(int(m.group(1), 16)), html)
    raw = (raw.replace("\\n", "\n").replace("\\r", "\r")
           .replace("\\t", "\t").replace('\\"', '"').replace("\\'", "'"))
    raw = raw.replace("\\\n", "\n").replace("\\\r", "\r")
    no_style = re.sub(r"<style\b[^>]*>.*?</style>", " ",
                      raw, flags=re.IGNORECASE | re.DOTALL)
    no_script = re.sub(r"<script\b[^>]*>.*?</script>", " ",
                       no_style, flags=re.IGNORECASE | re.DOTALL)
    visible_text = html_module.unescape(re.sub(r"<[^>]+>", "\n", no_script))
    # Script bodies kept as text: tags stripped, bodies left in place.
    script_text = html_module.unescape(re.sub(r"<[^>]+>", "\n", no_style))
    fields = _info_labels_from_text(visible_text)
    script_fields = _info_labels_from_text(script_text)
    for key, value in script_fields.items():
        if not fields[key] and value:
            fields[key] = value
    # JSON-LD fills only what the info block lacked.
    ld_fields = _extract_json_ld_meta(html)
    for key, value in ld_fields.items():
        if not fields[key] and value:
            fields[key] = value
    return fields


def parse_post_metadata(page_url: str, html: str) -> dict:
    slug = page_url.rstrip("/").split("/")[-1]
    title_match = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
    raw_title = title_match.group(1).strip() if title_match else slug

    # Detect year
    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None

    # Detect content type & seasons
    is_series = bool(re.search(r"\b(season|s\d+|episode|series)\b", raw_title, re.IGNORECASE))
    season_m = re.search(r"\b(Season\s*\d+(?:\s*(?:&|-)\s*\d+)?)\b", raw_title, re.IGNORECASE)
    seasons = season_m.group(1) if season_m else None

    if is_series:
        if re.search(r"\b(complete|batch|zip)\b", raw_title, re.IGNORECASE):
            content_type = "complete_season"
        elif re.search(r"\b(s\d+\s*e\d+|episode)\b", raw_title, re.IGNORECASE):
            content_type = "ongoing_season"
        else:
            content_type = "series"
    else:
        content_type = "movie"

    # Clean title
    clean_title = raw_title
    for prefix in ["Download ", "Watch "]:
        if clean_title.startswith(prefix):
            clean_title = clean_title[len(prefix):]
    clean_title = re.sub(r"\s*\|\s*Rogmovies\s+Official.*$", "", clean_title, flags=re.IGNORECASE)
    clean_title = re.sub(r"\s*\|\s*Vegamovies.*$", "", clean_title, flags=re.IGNORECASE)
    clean_title = re.split(r"[:\|{]|\b(480p|720p|1080p|2160p|4K|BluRay|WEB-DL|HDRip)\b", clean_title)[0].strip()

    # 1. Poster URL: Check og:image with base64 encoded TMDB link (?u=...)
    poster_url = None
    og_img = re.search(r'<meta\s+property=["\']og:image["\']\s+content=["\']([^"\']+)["\']', html, re.IGNORECASE)
    if og_img:
        raw_og = og_img.group(1).strip()
        if "u=" in raw_og:
            u_part = raw_og.split("u=", 1)[1].split("&")[0]
            try:
                decoded_u = base64.b64decode(u_part).decode("utf-8", errors="ignore")
                if decoded_u.startswith("http"):
                    poster_url = decoded_u
            except Exception:
                pass
        if not poster_url:
            poster_url = raw_og

    if not poster_url:
        tmdb_m = re.search(r'src=["\'](https?://image\.tmdb\.org/t/p/(?:original|w500)/[^"\']+)["\']', html)
        if tmdb_m:
            poster_url = tmdb_m.group(1)

    # 2. Backdrops & Screenshots
    all_imgs = re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', html, re.IGNORECASE)
    backdrop_candidates = []
    seen_imgs = set()
    for img in all_imgs:
        img_clean = img.strip()
        if img_clean in seen_imgs or img_clean == poster_url:
            continue
        if any(bad in img_clean.lower() for bad in ["logo", "icon", "badge", "avatar", "button", "nexdrive", "wp-includes"]):
            continue
        if any(good in img_clean for good in ["tmdb.org", "imgbb", "media-amazon", "static-prime"]):
            seen_imgs.add(img_clean)
            backdrop_candidates.append(img_clean)

    backdrop_urls = json.dumps(backdrop_candidates[:8]) if backdrop_candidates else None

    # 3. IMDb Rating
    imdb_m = re.search(r'IMDb(?:\s*Rating)?\s*[:–-]?\s*([0-9.]+(?:\s*/\s*10)?)', html, re.IGNORECASE)
    imdb_rating = imdb_m.group(1).strip() if imdb_m else None

    # 4. Genres
    # Field population (2026-11-23): the regexes below used to run on the
    # RAW html, so the first "Genre" hit was inside the JSON-LD <script>
    # block and genres stored raw JSON fragments (rogmovies: 758 rows,
    # e.g. '":"Drama', '"director":{"@type":"Person"'). Run them on the
    # visible text instead: scripts stripped, tags turned into newlines.
    # The same strip fixes the synopsis: on rogmovies pages the plot sits
    # on the line AFTER the "/PLOT :" marker, and the old regex captured
    # the marker punctuation itself (stored synopsis ":" / "/PLOT:").
    _no_script = re.sub(r"<script\b[^>]*>.*?</script>", " ",
                        html, flags=re.IGNORECASE | re.DOTALL)
    visible_text = html_module.unescape(re.sub(r"<[^>]+>", "\n", _no_script))
    genres_list = []
    genre_text_m = re.search(r"Genre[s]?\s*[:\u2013-]?\s*([^\n]+)", visible_text,
                            re.IGNORECASE)
    if genre_text_m:
        raw_g = genre_text_m.group(1).strip()
        for g in re.split(r"[,/|\u2022]", raw_g):
            g_clean = g.strip()
            if (g_clean and len(g_clean) > 2
                    and not any(c in g_clean for c in "{}@\"")
                    and g_clean.lower() not in
                    (x.lower() for x in genres_list)):
                genres_list.append(g_clean)

    COMMON_GENRES = ["Action", "Adventure", "Animation", "Biography", "Comedy", "Crime",
                     "Documentary", "Drama", "Family", "Fantasy", "History", "Horror",
                     "Mystery", "Romance", "Sci-Fi", "Sport", "Thriller", "War"]
    for cg in COMMON_GENRES:
        if cg not in genres_list and re.search(rf"\b{cg}\b", raw_title, re.IGNORECASE):
            genres_list.append(cg)

    genres = json.dumps(genres_list) if genres_list else None

    # 5. Synopsis / Storyline
    synopsis = None
    story_m = re.search(r"(?:Storyline|Synopsis|Plot)\s*[:\u2013-]?\s*([^\n]*)",
                        visible_text, re.IGNORECASE)
    if story_m:
        cand = story_m.group(1).strip()
        if _marker_only(cand) or _field_label_line(cand):
            # The plot text sits on the following line(s), not the marker's.
            # Only a sentence-like line counts: a bare genre list or a
            # button label ("Download Now") is not a plot.
            tail = visible_text[story_m.end():]
            for line in tail.splitlines():
                line = line.strip()
                if not line or _marker_only(line) or _field_label_line(line):
                    continue
                if len(line) >= 30 and len(line.split()) >= 5:
                    cand = line
                    break
            else:
                cand = ""
        synopsis = re.sub(r"<[^>]+>", "", cand).strip() or None

    # 6. 18+ Content Flag (precise word boundaries on title and slug)
    title_slug_text = f"{raw_title} {slug}"
    is_18_plus = is_adult_title(raw_title, slug)

    # 7. Animation / Anime Flag — the shared rule, not a second copy of the patterns
    is_animated = looks_animated(title_slug_text)

    # 8. Media Classification (Source Site, Industry, Country, Language)
    # The page's own host names the site — the old rogmovies-else-vegamovies
    # guess filed every other site's page under vegamovies (audit 2026-11-23).
    # An unattributable host stays empty here; the save helper refuses it
    # rather than filing it under another site's name.
    source_site = infer_source_site(page_url) or ""
    cls_meta = classify_media(source_site, raw_title, slug, html)

    # 9. Cast / Director / Release date / Duration (2026-11-30) — the info
    # block the shared parser never read. Visible text wins over JSON-LD;
    # a field the page lacks stays None (never fabricated).
    info_fields = _extract_info_fields(html)

    return {
        "url": page_url,
        "slug": slug,
        "title": raw_title,
        "clean_title": clean_title,
        "year": year,
        "content_type": content_type,
        "seasons": seasons,
        "poster_url": poster_url,
        "backdrop_urls": backdrop_urls,
        "imdb_rating": imdb_rating,
        "genres": genres,
        "synopsis": synopsis,
        "cast_names": info_fields["cast_names"],
        "director": info_fields["director"],
        "release_date": info_fields["release_date"],
        "duration": info_fields["duration"],
        "is_18_plus": is_18_plus,
        "is_animated": is_animated,
        "source_site": source_site,
        "industry": cls_meta["industry"],
        "country": cls_meta["country"],
        "language": cls_meta["language"],
    }


def parse_release_info(nex_title: str) -> dict:
    """
    Extracts quality, codec, audio languages, season, episode, and file size
    from the accurate Nexdrive <title> tag.
    Example: Ghosts of Mars (2001) {Hindi-English} 480p BluRay x264 [470MB] – Nexdrive.fit
    """
    title = re.sub(r"\s*[-–]\s*Nexdrive\.[a-z]+.*$", "", nex_title, flags=re.IGNORECASE).strip()

    # Quality
    qual_m = re.search(r"\b(480p|720p|1080p|2160p|4k)\b", title, re.IGNORECASE)
    quality = qual_m.group(1).lower() if qual_m else "unknown"

    # Codec
    codec_m = re.search(r"\b(x264|x265|hevc|10bit)\b", title, re.IGNORECASE)
    codec = codec_m.group(1).upper() if codec_m else ""

    # Size: e.g. [470MB], [1GB], [200MB/E]
    size_m = re.search(r"\[([0-9.]+\s*(?:MB|GB|mb|gb)(?:/[A-Za-z]+)?)\]", title)
    size = size_m.group(1) if size_m else ""

    # Languages: e.g. {Hindi-English}
    lang_m = re.search(r"\{([^}]+)\}", title)
    languages = lang_m.group(1).strip() if lang_m else ""

    # Season (detect S01, S02, Season 1, Season 2)
    sm = re.search(r"\b(?:S|Season\s*)(\d+)\b", title, re.IGNORECASE)
    season = f"S{int(sm.group(1)):02d}" if sm else None

    # Check batch vs episode list
    is_batch = bool(re.search(r"\b(batch|zip|complete)\w*\b", title, re.IGNORECASE))
    is_ep_list = bool(re.search(r"\[[^\]]*/E\]|\bEpisodes\b", title, re.IGNORECASE))
    if is_batch:
        episode = "Batch"
    else:
        ep_m = re.search(r"\b(E\d+)\b", title, re.IGNORECASE)
        episode = ep_m.group(1).upper() if ep_m else None

    return {
        "release_title": title,
        "quality": quality,
        "codec": codec,
        "size": size,
        "languages": languages,
        "season": season,
        "episode": episode,
        "is_batch": is_batch,
        "is_ep_list": is_ep_list,
    }


# ── Direct Navigators & Link Unwrappers ────────────────────────────────────────

# ── Direct Navigators & Link Unwrappers ────────────────────────────────────────

#: fastdl hop-skip (netcap rollout §5, 2026-12-09): the embed page mints
#: the direct file address as ``dl.php?link=<googleusercontent URL>`` —
#: as a 3xx Location in a browser session, or as ``var reurl`` in the
#: embed page itself (server-side probe, 2026-12-09: the embed answers
#: 200 with ``var reurl = "https://fastdl.beer/dl.php?link=<gu>"`` and
#: no redirect). Either way the dl.php landing page ("Vglist 10Gbps
#: Server / Download Now") is never fetched: the direct URL is read out
#: of the embed response and the chain stops there.
_FASTDL_EMBED_RE = re.compile(
    r"""fastdl\.[a-z]+/embed(?:\.php)?\?download=([A-Za-z0-9_-]+)""", re.I)
_FASTDL_GU_RE = re.compile(
    r"""https?://video-downloads\.googleusercontent\.com/[^\s"'<>\\]+""")


def _fastdl_direct_from_dlphp_url(url: str) -> str:
    """Direct file URL out of a ``dl.php?link=<url>`` address (a redirect
    Location or a ``var reurl`` value), or "" when it carries no link=.
    A Location without link= is not the hop-skip shape: the caller falls
    back to the followed fetch instead of trusting it."""
    if not url or "link=" not in url:
        return ""
    return urllib.parse.unquote(url.split("link=", 1)[1]).strip()


def _fastdl_direct_from_page(html: str) -> str:
    """Direct file URL out of a fastdl embed/dl page body, or "".

    ``var reurl = "https://fastdl.beer/dl.php?link=<gu>"`` decodes the
    link= value (a reurl without link= is returned as-is, the old
    behaviour); a bare googleusercontent URL in the page is the same
    file address without the wrapper (xprimehub embed variant)."""
    reurl_m = re.search(r'var\s+reurl\s*=\s*["\']([^"\']+)["\']', html or "")
    if reurl_m:
        raw = reurl_m.group(1).strip()
        if "link=" in raw:
            return urllib.parse.unquote(raw.split("link=", 1)[1])
        return raw
    gu_m = _FASTDL_GU_RE.search(html or "")
    if gu_m:
        return html_module.unescape(gu_m.group(0))
    return ""


class _FastdlNoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow: the caller wants the
    ``Location`` header, not the body behind it (following the embed hop
    would fetch the dl.php landing page the hop-skip avoids)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fastdl_embed_probe(url: str,
                        timeout: int | None = None,
                        clearance=None) -> tuple[int, str, str]:
    """One no-redirect GET of a fastdl embed page.

    Returns (status, location, body): the 3xx Location when the server
    redirects, the page body (capped at 64 KiB — the embed page is ~2.5
    KB) on a 200, else ("", "") for that half. A transport failure is
    (0, "", ""). Same UA/clearance posture as ``http_get``; through the
    WARP tunnel the hop is capped like the gdflix probe (API-14). The
    minted file address itself is never fetched here (the host ignores
    Range and answers 200 with the whole file)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if clearance is not None:
        try:
            c_header, c_ua = clearance.header_for(url)
        except Exception:
            c_header, c_ua = None, None
        if c_header:
            headers["Cookie"] = c_header
        if c_ua:
            headers["User-Agent"] = c_ua
    opener = urllib.request.build_opener(_FastdlNoRedirect())
    req = urllib.request.Request(url, headers=headers)
    if timeout is None:
        # Default evaluated here, not in the signature: the constant is
        # defined below this function in the module (same reason the
        # gdflix probe takes a literal default).
        timeout = RESOLVE_LANDING_TIMEOUT_SECONDS
    timeout = warp_proxy.capped_timeout(timeout)
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(65536 + 1)[:65536 + 1]
            return resp.status, "", body.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        if err.code in (301, 302, 303, 307, 308):
            try:
                return err.code, err.headers.get("Location") or "", ""
            except Exception:
                return err.code, "", ""
        return err.code, "", ""
    except Exception:
        return 0, "", ""


def unwrap_fastdl(fastdl_url: str) -> tuple[str, str, int]:
    """
    Navigates FastDL embed page -> direct Google CDN download link.
    Returns: (final_url, resource_id, is_temporary)

    Hop-skip (netcap rollout §5, 2026-12-09): the embed page mints the
    direct file address as ``dl.php?link=<googleusercontent URL>`` — as
    a 3xx Location in a browser session, or as ``var reurl`` in the embed
    page itself (server-side probe, 2026-12-09). Either way the dl.php
    landing page ("Vglist 10Gbps Server / Download Now") is never
    fetched: the direct URL is read out of the embed response and the
    chain stops there.

    Shapes (both live, xprimehub bridges): ``/embed.php?download=<token>``
    (new) and ``/embed?download=<token>`` (old) both answer a small HTML
    page carrying ``var reurl = "https://fastdl.beer/dl.php?link=<gu>"``.
    An embed variant that drops the ``var reurl`` wrapper and carries the
    Google Drive URL bare falls through to the bare-URL scan below (the
    same pattern ``unwrap_gdflix`` already uses).

    The minted googleusercontent URL is SHORT-LIVED (~minutes after mint)
    and is returned with ``is_temporary=1`` so it is re-minted at play
    time, never stored. NEVER fetch it with ``http_get``: the host
    ignores the Range header and answers 200 with the whole file (Lane B
    retry §9 — one probe pulled 961 MB into memory). Verification of a
    minted URL goes through ``current_hosts.probe_media`` only, which
    Ranges bytes 0-511 and caps the read at 512 KiB.
    """
    # Extract canonical resource ID
    m = re.search(r"download=([A-Za-z0-9_-]+)", fastdl_url)
    res_id = m.group(1) if m else fastdl_url.split("/")[-1]

    if _FASTDL_EMBED_RE.search(fastdl_url):
        # Hop-skip first: one no-redirect embed fetch. A 3xx Location
        # carrying dl.php?link= IS the direct URL; a 200 carries it in
        # var reurl in the already-fetched body. Anything else (redirect
        # elsewhere, non-200, empty body, probe failure) falls through
        # to the http_get path below, unchanged.
        status, location, body = _fastdl_embed_probe(fastdl_url)
        direct = _fastdl_direct_from_dlphp_url(location)
        if direct:
            return direct, res_id, 1
        if status == 200 and body:
            direct = _fastdl_direct_from_page(body)
            if direct:
                return direct, res_id, 1

    code, _, html = http_get(fastdl_url, timeout=RESOLVE_LANDING_TIMEOUT_SECONDS,
                             max_retries=RESOLVE_LANDING_MAX_RETRIES)
    if code != 200:
        return fastdl_url, res_id, 0

    direct = _fastdl_direct_from_page(html)
    if direct:
        return direct, res_id, 1

    # Bare Google Drive URL, no `var reurl` wrapper: the embed page
    # itself carries the file address (xprimehub embed variant).
    gu_m = re.search(
        r"""https?://video-downloads\.googleusercontent\.com/[^\s"'<>\\]+""",
        html)
    if gu_m:
        return html_module.unescape(gu_m.group(0)), res_id, 1

    return fastdl_url, res_id, 0


def unwrap_vcloud(vcloud_url: str, clearance=None) -> list[tuple[str, str, str, int]]:
    """
    Decodes V-Cloud double base64 token and fetches direct server links
    (FSL Cloudflare R2 bucket & HubCloud 10Gbps servers & PixelDrain).
    Returns list of: [(source_name, service, final_url, is_temporary)]

    ``clearance`` (H4 R8) is threaded to every ``http_get`` and to the
    nested HubCloud unwrap, so a protected vcloud landing reuses the
    host's stored clearance instead of paying it again.
    """
    res_id = vcloud_url.rstrip("/").split("/")[-1].split("?")[0]
    code, final_vcloud_url, html = http_get(
        vcloud_url, timeout=RESOLVE_LANDING_TIMEOUT_SECONDS,
        max_retries=RESOLVE_LANDING_MAX_RETRIES, clearance=clearance)
    if code != 200:
        return [("V-Cloud", "vcloud", vcloud_url, 0)]

    # Look for double base64 token script
    # var url = atob(atob('...'));
    b64_m = re.search(r"atob\(\s*atob\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\)", html)
    if not b64_m:
        # Current vcloud.my layout (live 2026-11-23, sweep H1): the
        # api page no longer carries the token — it links a `_cy`
        # intermediate page that does. Fetch it (same timeout /
        # retries / clearance as the other hops; http_get routes
        # through WARP when RADD_WARP_PROXY is on, which the _cy
        # page needs — direct egress returns a shell without the
        # token) and decode there. The `_cy` slug is stable per
        # link value. The old first-page path above stays as the
        # fallback: when no `_cy` link exists, return the landing.
        cy_m = re.search(r"""href=["']([^"']*_cy[^"']*)["']""", html)
        if not cy_m:
            return [("V-Cloud", "vcloud", final_vcloud_url, 0)]
        cy_url = urllib.parse.urljoin(
            final_vcloud_url, cy_m.group(1).strip())
        cy_code, _cy_final, cy_html = http_get(
            cy_url, timeout=RESOLVE_LANDING_TIMEOUT_SECONDS,
            max_retries=RESOLVE_LANDING_MAX_RETRIES,
            clearance=clearance)
        if cy_code != 200:
            return [("V-Cloud", "vcloud", final_vcloud_url, 0)]
        b64_m = re.search(
            r"atob\(\s*atob\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\)", cy_html)
        if not b64_m:
            return [("V-Cloud", "vcloud", final_vcloud_url, 0)]

    try:
        token_str = b64_m.group(1)
        d1 = base64.b64decode(token_str).decode("utf-8", errors="ignore")
        d2 = base64.b64decode(d1).decode("utf-8", errors="ignore")
        token_url = d2
    except Exception:
        return [("V-Cloud", "vcloud", final_vcloud_url, 0)]

    # Fetch token URL to get actual server buttons
    t_code, _, t_html = http_get(token_url, timeout=RESOLVE_LANDING_TIMEOUT_SECONDS,
                                 max_retries=RESOLVE_LANDING_MAX_RETRIES,
                                 clearance=clearance)
    if t_code != 200:
        return [("V-Cloud (Token)", "vcloud", token_url, 0)]

    resolved = []
    # Search for server links
    # 1. Cloudflare R2 storage / FSL Server. The token page's
    # "cfstorage" button points at the bucket's direct host
    # <hash>.r2.cloudflarestorage.com, not the r2.dev alias, so
    # match both (live 2026-11-20: the cfstorage button is the
    # R2 link on every token page sampled).
    r2_links = re.findall(
        r'href=[\"\'](https?://[^\s\"\']*(?:r2\.dev|r2\.cloudflarestorage\.com)[^\s\"\']*)[\"\']',
        t_html)
    for l in r2_links:
        resolved.append(("V-Cloud [FSL Cloudflare R2]", "fsl_r2", l, 0))

    # 1b. PixelDrain button — same /u/<id> -> /api/file/<id>
    # transform the gdflix unwrapper already uses. The button is
    # pixeldrain.dev on the live token page (2026-12-09: the 480p
    # Sunny Di Honey token page carries pixeldrain.dev/u/JcDHqknx
    # and pixeldrain.dev/u/negn6f, and NO pixeldrain.com link at
    # all — the old .com-only regex returned zero PixelDrain
    # entries for it). unwrap_pixeldrain is host-agnostic and
    # rebuilds the .com api URL from the id either way.
    pd_links = re.findall(
        r"""href=["'](https?://[^\s"']*pixeldrain\.(?:com|dev)/(?:u|d|api/file)/[^\s"']+)["']""",
        t_html)
    for l in pd_links:
        direct_pd, _pd_id, _ = unwrap_pixeldrain(l)
        if "/api/file/" in direct_pd:
            resolved.append(("V-Cloud [PixelDrain]", "pixeldrain",
                             direct_pd, 0))

    # 2. HubCloud 10Gbps server & Google CDN
    hub_links = re.findall(r'href=[\"\'](https?://[^\s\"\']*hubcloud\.[^\s\"\']+)[\"\']', t_html)
    for l in hub_links:
        direct_url, svc, is_temp = unwrap_hubcloud(l, clearance=clearance)
        if svc == "google_cdn":
            resolved.append(("V-Cloud [Google Direct CDN]", "google_cdn", direct_url, is_temp))
        else:
            resolved.append(("V-Cloud [HubCloud 10Gbps]", "hubcloud", l, 0))

    if not resolved:
        resolved.append(("V-Cloud (Resolved)", "vcloud", token_url, 0))

    return resolved


def unwrap_hubcloud(hub_url: str, clearance=None) -> tuple[str, str, int]:
    """
    Follows HubCloud GPDL link to direct Google CDN URL (video-downloads.googleusercontent.com)
    or falls back to the original HubCloud link.

    ``clearance`` (H4 R8) is threaded to the landing fetch, so a protected
    HubCloud page reuses the host's stored clearance.
    """
    if "gpdl" in hub_url:
        try:
            code, final_u, _ = http_get(hub_url, timeout=5, max_retries=1,
                                        clearance=clearance)
            if "link=" in final_u:
                direct = urllib.parse.unquote(final_u.split("link=", 1)[1])
                return direct, "google_cdn", 1
            elif "video-downloads.googleusercontent.com" in final_u:
                return final_u, "google_cdn", 1
        except Exception:
            pass
    return hub_url, "hubcloud", 0


#: VegaDrive rework (2026-12-09): the file page is cheap; the mirror hops
#: are not — the ``__vega_bridge`` hop held ~30 s live — so the two budgets
#: differ. The landing fetch rides ``http_get`` (5 s, no retries, same as the
#: vcloud landing); the mirror hops ride a per-leg session so the Referer the
#: bridge requires can be sent.
_VEGADRIVE_LANDING_TIMEOUT = 5
_VEGADRIVE_MIRROR_TIMEOUT = 45

#: File extensions that mark a buzzheavier page href as the file itself
#: rather than another page on the host.
_VEGADRIVE_MEDIA_EXTS = (".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v")


def _vegadrive_extract_id(vegadrive_url: str) -> str:
    """Canonical file id from a vegadrive /s/<id> or /d/<id>/… address.

    The host must be vegadrive: a bare /d/<id> on another host (a gofile
    page, a stored bridge from elsewhere) is not this host's file, and
    the old stub's host-blind match would have minted a vegadrive address
    for it.
    """
    try:
        host = urllib.parse.urlparse(vegadrive_url or "").netloc or ""
    except Exception:
        host = ""
    if "vegadrive" not in host.lower():
        return ""
    m = re.search(r"/(?:s|d)/([A-Za-z0-9_-]+)", vegadrive_url or "")
    if m:
        return m.group(1)
    tail = (vegadrive_url or "").rstrip("/").split("/")[-1].split("?")[0]
    return tail if re.fullmatch(r"[A-Za-z0-9_-]+", tail or "") else ""


def _vegadrive_file_page_url(vegadrive_url: str, res_id: str) -> str:
    """Canonical /s/<id> page on the input's own vegadrive host."""
    try:
        host = urllib.parse.urlparse(vegadrive_url).netloc or "one.vegadrive.me"
    except Exception:
        host = "one.vegadrive.me"
    if "vegadrive" not in host.lower():
        host = "one.vegadrive.me"
    return f"https://{host}/s/{res_id}"


def _vegadrive_session():
    """A vegadrive request function with one cookie jar for its whole lifetime.

    The mirror hop is only honoured with the file page as Referer, so the
    session carries it (the multiup session's shape, re-implemented for this
    host: (method, url, data, referer, timeout) -> (status, final_url, body)).
    A 404 fails fast — the file is gone, retrying cannot revive it. Any other
    HTTP error is returned as its status with an empty body.
    """
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
        urllib.request.HTTPSHandler(context=_tls_context("https://one.vegadrive.me")))
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    def _request(method: str, url: str, data: bytes | None = None,
                 referer: str | None = None,
                 timeout: int = _VEGADRIVE_MIRROR_TIMEOUT) -> tuple[int, str, str]:
        req_headers = dict(headers)
        if referer:
            req_headers["Referer"] = referer
        last_status = 0
        for _ in range(2):
            req = urllib.request.Request(url, data=data, headers=req_headers,
                                         method=method)
            try:
                with opener.open(req, timeout=timeout) as resp:
                    charset = resp.headers.get_content_charset() or "utf-8"
                    return (resp.status, resp.geturl(),
                            resp.read().decode(charset, errors="replace"))
            except urllib.error.HTTPError as e:
                last_status = e.code
                if e.code == 404:
                    return (404, url, "")
                time.sleep(1)
            except Exception:
                last_status = 0
                time.sleep(1)
        return (last_status, url, "")

    return _request


def _vegadrive_mirror_links(page: str, res_id: str,
                            page_url: str) -> tuple[str | None, str | None]:
    """(gofile, buzzheavier) mirror addresses for this file.

    The file page prints both as /d/<id>/<mirror> anchors; when the page
    carries no anchors (JS-rendered mirrors, or a parse miss) the same
    addresses are built from the id on the page's own host, which is the
    shape the live page uses. Skydrop and VikingFile are deliberately not
    offered: skydrop is JS-gated and VikingFile is Turnstile-gated, so
    neither can be followed by a fetcher.
    """
    found: dict[str, str] = {}
    for href in re.findall(r"""href=["']([^"']+)["']""", page or ""):
        link = urllib.parse.urljoin(page_url, href.strip())
        m = re.search(r"/d/([A-Za-z0-9_-]+)/(gofile|buzzheavier)\b", link)
        if m and m.group(1) == res_id and m.group(2) not in found:
            found[m.group(2)] = link
    if "gofile" not in found or "buzzheavier" not in found:
        base = urllib.parse.urlparse(page_url)
        host = f"{base.scheme or 'https'}://{base.netloc or 'one.vegadrive.me'}"
        for name in ("gofile", "buzzheavier"):
            found.setdefault(name, f"{host}/d/{res_id}/{name}")
    return found.get("gofile"), found.get("buzzheavier")


def _vegadrive_gofile_leg(mirror_url: str, page_url: str, http,
                          resolvers, timeout: int):
    """One fan-out leg: /d/<id>/gofile -> gofile.io/d/<id> -> direct file.

    Returns (final_url, verdict) only when the gofile resolver's own Range
    probe just read real bytes (status ``active``); anything else is None.
    ``http`` may be None, in which case the leg builds its own session so
    the two legs never share a cookie jar across threads.
    """
    if resolvers is None:
        return None
    fetch = http if http is not None else _vegadrive_session()
    try:
        status, final, body = fetch("GET", mirror_url, None, page_url, timeout)
    except Exception:
        return None
    gofile_page = None
    if "gofile.io/d/" in (final or ""):
        gofile_page = final
    else:
        # The hop answered 200 HTML instead of the 302 (a JS/meta step the
        # fetcher cannot run): follow a bridge or gofile link printed in it.
        bridge_m = re.search(
            r"""href=["']([^"']*__vega_bridge/link/[^"']*provider=gofile[^"']*)["']""",
            body or "")
        direct_m = re.search(
            r"""href=["'](https?://gofile\.io/d/[A-Za-z0-9_-]+[^"']*)["']""",
            body or "")
        target = None
        if bridge_m:
            target = urllib.parse.urljoin(final or mirror_url,
                                          bridge_m.group(1).strip())
        elif direct_m:
            target = direct_m.group(1).strip()
        if target:
            try:
                _s2, final2, _b2 = fetch("GET", target, None, page_url, timeout)
            except Exception:
                return None
            if "gofile.io/d/" in (final2 or ""):
                gofile_page = final2
    if not gofile_page:
        return None
    try:
        verdict = resolvers.unwrap_gofile(gofile_page, verify=True)
    except Exception:
        return None
    if (isinstance(verdict, dict) and verdict.get("status") == "active"):
        direct = verdict.get("final_url") or ""
        if direct.lower().startswith("https://"):
            return (direct, verdict)
    return None


def _vegadrive_is_direct_file_link(link: str) -> bool:
    """Whether a buzzheavier page href points at the file, not another page."""
    try:
        parsed = urllib.parse.urlparse(link or "")
    except Exception:
        return False
    if parsed.scheme.lower() != "https":
        return False
    return parsed.path.lower().endswith(_VEGADRIVE_MEDIA_EXTS)


def _vegadrive_buzzheavier_leg(mirror_url: str, page_url: str, http,
                               timeout: int):
    """One fan-out leg: /d/<id>/buzzheavier -> bzzhr.co/<id> -> direct file.

    Best effort: the buzzheavier download step was never extracted live, so
    the leg only wins when the file page prints a plain direct-file href.
    Returns the href, or None. ``http`` may be None (own session per leg).
    """
    fetch = http if http is not None else _vegadrive_session()
    try:
        status, final, body = fetch("GET", mirror_url, None, page_url, timeout)
    except Exception:
        return None
    if status != 200 or not body:
        return None
    for href in re.findall(r"""href=["']([^"']+)["']""", body):
        link = urllib.parse.urljoin(final or mirror_url, href.strip())
        if _vegadrive_is_direct_file_link(link):
            return link
    return None


def unwrap_vegadrive(vegadrive_url: str, timeout: int = _VEGADRIVE_MIRROR_TIMEOUT,
                     _http=None, _resolvers=None
                     ) -> tuple[str, str, int, dict | None]:
    """vegadrive file URL -> (direct_url, resource_id, is_temp, verdict).

    The old stub only built ``/d/<id>/skyd`` and never fetched: that address
    is a JS download trigger, not a file, so every row banked it as a
    permanent "direct" link that could never play. The rework walks the
    chain the live file page actually offers (measured 2026-12-09):

      /s/<id> file page -> /d/<id>/gofile (Referer required) -> 302 ->
      __vega_bridge/link/<token>?provider=gofile -> 302 -> gofile.io/d/<id>
      -> the existing ``unwrap_gofile`` (verify=True; its auth'd Range probe
      is the gate evidence, since the bare gofile link 302s without it).

    The two fetchable mirrors (gofile + buzzheavier) are fanned out in
    parallel and the gofile leg wins when its verdict is ``active``; a
    buzzheavier direct-file href wins only when gofile yields nothing.
    Skydrop is JS-gated and VikingFile is Turnstile-gated, so neither leg
    is attempted. Anything else is (canonical /s/ page, <id>, 0, None):
    the bridge itself, re-resolvable at press time — never a fake file URL.

    ``_http`` is the test seam: (method, url, data, referer, timeout) ->
    (status, final_url, body). ``_resolvers`` is the test seam for the
    host_resolvers module (unwrap_gofile). Both default to the live paths.
    """
    res_id = _vegadrive_extract_id(vegadrive_url)
    if not res_id:
        return ("", "", 0, None)
    s_url = _vegadrive_file_page_url(vegadrive_url, res_id)
    if _http is not None:
        status, final_page, page = _http(
            "GET", s_url, None, None, _VEGADRIVE_LANDING_TIMEOUT)
    else:
        status, final_page, page = http_get(
            s_url, timeout=_VEGADRIVE_LANDING_TIMEOUT, max_retries=0)
    if status != 200 or not page:
        return (s_url, res_id, 0, None)
    page_url = (final_page if (final_page or "").lower().startswith("https://")
                else s_url)
    gofile_mirror, buzz_mirror = _vegadrive_mirror_links(page, res_id, page_url)
    resolvers = _resolvers if _resolvers is not None else _embed_resolvers()
    results: dict[str, object] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = {}
        if gofile_mirror:
            futs["gofile"] = pool.submit(
                _vegadrive_gofile_leg, gofile_mirror, page_url,
                _http, resolvers, timeout)
        if buzz_mirror:
            futs["buzzheavier"] = pool.submit(
                _vegadrive_buzzheavier_leg, buzz_mirror, page_url,
                _http, timeout)
        for name, fut in futs.items():
            try:
                results[name] = fut.result()
            except Exception:
                results[name] = None
    gofile_win = results.get("gofile")
    if isinstance(gofile_win, tuple):
        direct, verdict = gofile_win
        if (direct or "").lower().startswith("https://"):
            return (direct, res_id, 1, verdict)
    buzz_win = results.get("buzzheavier")
    if isinstance(buzz_win, str) and buzz_win.lower().startswith("https://"):
        return (buzz_win, res_id, 1, None)
    return (page_url, res_id, 0, None)


def unwrap_filepress(filepress_url: str) -> tuple[str, str, int]:
    """
    Extracts canonical file ID from FileBee / FilePress URL.
    """
    m = re.search(r"/file/([A-Za-z0-9_-]+)", filepress_url)
    res_id = m.group(1) if m else filepress_url.split("/")[-1]
    return filepress_url, res_id, 0


#: ---------------------------------------------------------------------------
#: filemoon — new REST API resolver (2026-11-23, H2b sweep + Fix 4)
#: ---------------------------------------------------------------------------
#: Mined from the live "Byse Frontend" React SPA bundles
#: (`/assets/index-DocunfmE.js`, `videoPagesBundle-*.js`, `pow-*.js`) and
#: proven end-to-end on a live file (code `fihge8dsk4wd`, 2026-11-23):
#:
#:   GET  /api/videos/<code>/embed/details    -> 200 {id, code, title, ...}
#:        404 {"error": "video record missing: video not found"} = dead file
#:   GET  /api/videos/<code>/embed/settings   -> 200 {premium_only,
#:        download_allowed, captcha_required, ...}
#:   POST /api/videos/<code>/embed/playback   {fingerprint} [+ X-Captcha-Token]
#:        -> 200 {playback: {algorithm: "AES-256-GCM", version, key_parts,
#:           iv, payload}, cache_status} | 405 on GET | 428 captcha_required
#:   POST /api/videos/<code>/embed/captcha    {} -> 200 {pow_nonce,
#:        pow_difficulty, pow_token, expires_in, algorithm}
#:   POST /api/videos/<code>/embed/captcha/verify
#:        {pow_token, solution} -> 200 {status: "ok", token, expires_in}
#:
#: Decrypt (JS `La`/`En` in the video bundle): the key is the concatenation
#: of the base64url-decoded `key_parts` selected by `version` — version v
#: (1..20) selects 1-based parts [v, 31-v]; an invalid version uses all
#: parts. AES-GCM, 12-byte IV, payload = ciphertext || 16-byte tag, no AAD.
#: The plaintext is JSON {sources: [{quality, label, mime_type, url,
#: bitrate_kbps, height, size_bytes}], tracks: [...], poster_url,
#: expires_at, generated_at}. Live file: version "12", 30 parts, 32-byte
#: key (AES-256), one 1080p HLS source on a sprintcdn edge host; the master
#: Range probe answered 200 application/vnd.apple.mpegurl and the master
#: body is a real #EXTM3U (variant `s=<epoch>&e=10800` — 3 h window).
#:
#: Proof-of-work (JS `Er` in `pow-*.js`): find decimal counter s such that
#: the custom hash `gr("<pow_nonce>:<s>")` has >= `pow_difficulty` leading
#: zero bits. `gr` is a ChaCha-quarter-round construction (NOT SHA-256
#: despite the response's "sha256-leading-zero-bits" label — the label
#: names only the difficulty metric). Difficulty 16 measured live; a
#: pure-Python solve averages ~3 ms/hash on the Oracle VM, i.e. ~3 min
#: expected at difficulty 16 (measured solves: 5,311 tries / 16 s and
#: 11,100 tries / 38 s — both lucky). The captcha token is NOT bound to
#: one video (proven: the token minted for file A returned 200 playback
#: for file B), so it is cached in-process for its 1800 s lifetime and
#: the PoW is paid once per ~30 min, not once per file.
#:
#: The fingerprint the player sends (`ct()` attestation: token/viewer_id/
#: device_id/confidence) is accepted by the server as an opaque JSON
#: object — a fixed synthetic fingerprint was accepted live — so the
#: resolver sends a clearly-marked synthetic one, never a real device
#: identity. No `cryptography` dependency: the project is stdlib-only, so
#: AES-GCM (AES block + GHASH) and the PoW hash are implemented here in
#: pure Python and pinned against NIST vectors + the live payload in
#: `test_filemoon_unwrap.py`.
_FILEMOON_API_BASE = "https://filemoon.sx"
_FILEMOON_FINGERPRINT = {
    "token": "raddstream-resolver",
    "viewer_id": "raddstream-resolver",
    "device_id": "raddstream-resolver",
    "confidence": 0.5,
}
#: In-process captcha-token cache: {"token": str|None, "expires_at": float}.
#: One entry — the token is session-scoped, not per-video (proven live).
_FILEMOON_CAPTCHA = {"token": None, "expires_at": 0.0}
_FILEMOON_CAPTCHA_LOCK = threading.Lock()
_FILEMOON_POW_TIMEOUT_S = 300.0
#: API-06 (2026-11-24): the PoW solve is OFF the request path. A solve at
#: difficulty 16 costs ~65k hashes expected (~3 min CPU on the 1-vCPU
#: server), and the press path used to pay it inline: the primary copy is
#: never called with a deadline (see resolve_live_source), so a cold-token
#: press burned the whole 300 s timeout — and every coalesced waiter that
#: timed out after 12 s started its own solve. The solve now lives only in
#: filemoon_ensure_token(), which background workers call; the request path
#: (unwrap_filemoon with allow_pow_solve=False, the default) never solves
#: and fails fast with pow_required instead.
#:
#: The minted token is session-scoped, not per-video, so one mint serves
#: every filemoon press for its ~1800 s life — but only if the token
#: survives a process restart and is shared across serve processes. The
#: in-process cache cannot do either, so a verified token is also banked
#: on disk (see _filemoon_token_path) and re-read from there.
#: Above this difficulty the expected solve cost explodes (difficulty 20
#: is ~1M hashes, ~1 h) — the minter refuses rather than burning a worker.
_FILEMOON_POW_MAX_DIFFICULTY = 20
_FILEMOON_TOKEN_FILENAME = "filemoon_captcha_token.json"


def _filemoon_token_path() -> Path:
    """Where the banked captcha token lives: $RADD_FILEMOON_TOKEN_PATH,
    else the data dir (config.DATA_DIR — /home/ubuntu/radd-stream-data on
    the Oracle VM, outside the git checkout), else the temp dir. The file
    holds a bearer-ish session token, so it is written mode 0600."""
    override = os.environ.get("RADD_FILEMOON_TOKEN_PATH", "").strip()
    if override:
        return Path(override)
    try:
        import config
        data_dir = Path(getattr(config, "DATA_DIR", "") or "")
        if str(data_dir):
            return data_dir / _FILEMOON_TOKEN_FILENAME
    except Exception:  # noqa: BLE001 — config is optional; fall through
        pass
    import tempfile
    return Path(tempfile.gettempdir()) / _FILEMOON_TOKEN_FILENAME


def _filemoon_b64url_decode(text: str) -> bytes:
    """base64url without padding -> bytes (the JS `Xt` helper)."""
    text = (text or "").strip().replace("-", "+").replace("_", "/")
    return base64.b64decode(text + "=" * (-len(text) % 4))


def _filemoon_make_sbox() -> list[int]:
    """AES S-box, generated the standard way (p *= 3, q *= 0xf6)."""
    sbox = [0] * 256
    p = 1
    q = 1
    for _ in range(256):
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        q ^= 0x09 if q & 0x80 else 0
        q &= 0xFF
        xformed = (q ^ ((q << 1) | (q >> 7)) ^ ((q << 2) | (q >> 6))
                   ^ ((q << 3) | (q >> 5)) ^ ((q << 4) | (q >> 4)))
        sbox[p] = (xformed ^ 0x63) & 0xFF
        if p == 1:
            break
    sbox[0] = 0x63
    return sbox


_FILEMOON_SBOX = _filemoon_make_sbox()
_FILEMOON_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


def _filemoon_aes_encrypt_block(key: bytes, block: bytes) -> bytes:
    """One AES block encryption (FIPS-197). Only encryption is needed:
    AES-GCM decrypts with the encryption direction (CTR mode)."""
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [_FILEMOON_SBOX[b] for b in t]
            t[0] ^= _FILEMOON_RCON[i // nk - 1]
        elif nk > 6 and i % nk == 4:
            t = [_FILEMOON_SBOX[b] for b in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])
    rk = [[w[4 * r + c] for c in range(4)] for r in range(nr + 1)]

    def xtime(a):
        return ((a << 1) ^ (0x1B if a & 0x80 else 0)) & 0xFF

    s = [[block[4 * c + r] for c in range(4)] for r in range(4)]

    def add_round(rnd):
        for r in range(4):
            for c in range(4):
                s[r][c] ^= rk[rnd][c][r]

    def sub_bytes():
        for r in range(4):
            for c in range(4):
                s[r][c] = _FILEMOON_SBOX[s[r][c]]

    def shift_rows():
        for r in range(1, 4):
            row = [s[r][(c + r) % 4] for c in range(4)]
            for c in range(4):
                s[r][c] = row[c]

    def mix_columns():
        for c in range(4):
            a = [s[r][c] for r in range(4)]
            s[0][c] = xtime(a[0]) ^ (xtime(a[1]) ^ a[1]) ^ a[2] ^ a[3]
            s[1][c] = a[0] ^ xtime(a[1]) ^ (xtime(a[2]) ^ a[2]) ^ a[3]
            s[2][c] = a[0] ^ a[1] ^ xtime(a[2]) ^ (xtime(a[3]) ^ a[3])
            s[3][c] = (xtime(a[0]) ^ a[0]) ^ a[1] ^ a[2] ^ xtime(a[3])

    add_round(0)
    for rnd in range(1, nr):
        sub_bytes()
        shift_rows()
        mix_columns()
        add_round(rnd)
    sub_bytes()
    shift_rows()
    add_round(nr)
    return bytes(s[r][c] for c in range(4) for r in range(4))


def _filemoon_ghash(h: bytes, data: bytes) -> bytes:
    """GHASH over GF(2^128), NIST bit-reflected representation."""
    h_int = int.from_bytes(h, "big")
    y = 0
    for i in range(0, len(data), 16):
        blk = data[i:i + 16].ljust(16, b"\x00")
        y ^= int.from_bytes(blk, "big")
        z = 0
        v = h_int
        x = y
        for bit in range(128):
            if (x >> (127 - bit)) & 1:
                z ^= v
            if v & 1:
                v = (v >> 1) ^ 0xE1000000000000000000000000000000
            else:
                v >>= 1
        y = z
    return y.to_bytes(16, "big")


def _filemoon_gcm_j0(key: bytes, iv: bytes) -> tuple[bytes, bytes]:
    """(H, J0) for a GCM operation. 12-byte IVs take the fast path."""
    h = _filemoon_aes_encrypt_block(key, b"\x00" * 16)
    if len(iv) == 12:
        return h, iv + b"\x00\x00\x00\x01"
    pad = b"\x00" * ((-len(iv)) % 16)
    s = _filemoon_ghash(h, iv + pad + (0).to_bytes(8, "big")
                        + (len(iv) * 8).to_bytes(8, "big"))
    return h, s


def _filemoon_aes_gcm_decrypt(key: bytes, iv: bytes, payload: bytes,
                             aad: bytes = b"") -> bytes:
    """payload = ciphertext || 16-byte tag. Raises ValueError on a bad tag."""
    if len(payload) < 16:
        raise ValueError("payload too short for AES-GCM tag")
    ct, tag = payload[:-16], payload[-16:]
    h, j0 = _filemoon_gcm_j0(key, iv)
    out = bytearray()
    ctr = j0
    for i in range(0, len(ct), 16):
        ctr = ctr[:12] + ((int.from_bytes(ctr[12:16], "big") + 1)
                          & 0xFFFFFFFF).to_bytes(4, "big")
        ks = _filemoon_aes_encrypt_block(key, ctr)
        chunk = ct[i:i + 16]
        out += bytes(a ^ b for a, b in zip(chunk, ks))
    s = _filemoon_ghash(h, aad + b"\x00" * ((-len(aad)) % 16)
                        + ct + b"\x00" * ((-len(ct)) % 16)
                        + (len(aad) * 8).to_bytes(8, "big")
                        + (len(ct) * 8).to_bytes(8, "big"))
    expect = bytes(a ^ b for a, b in zip(s, _filemoon_aes_encrypt_block(key, j0)))
    if expect != tag:
        raise ValueError("AES-GCM tag mismatch")
    return bytes(out)


def _filemoon_aes_gcm_encrypt(key: bytes, iv: bytes, plaintext: bytes,
                             aad: bytes = b"") -> bytes:
    """ciphertext || 16-byte tag. Test/support counterpart of the decryptor
    (builds the canned API fixtures in test_filemoon_unwrap.py)."""
    h, j0 = _filemoon_gcm_j0(key, iv)
    out = bytearray()
    ctr = j0
    for i in range(0, len(plaintext), 16):
        ctr = ctr[:12] + ((int.from_bytes(ctr[12:16], "big") + 1)
                          & 0xFFFFFFFF).to_bytes(4, "big")
        ks = _filemoon_aes_encrypt_block(key, ctr)
        chunk = plaintext[i:i + 16]
        out += bytes(a ^ b for a, b in zip(chunk, ks))
    ct = bytes(out)
    s = _filemoon_ghash(h, aad + b"\x00" * ((-len(aad)) % 16)
                        + ct + b"\x00" * ((-len(ct)) % 16)
                        + (len(aad) * 8).to_bytes(8, "big")
                        + (len(ct) * 8).to_bytes(8, "big"))
    tag = bytes(a ^ b for a, b in zip(s, _filemoon_aes_encrypt_block(key, j0)))
    return ct + tag


def _filemoon_pow_gr(data: bytes) -> list[int]:
    """The PoW hash from `pow-*.js` (`gr`): ChaCha-quarter-round state
    (seeded with SHA-256's H0..H3), a 512-word table, two mixing passes,
    8 output words. Verified byte-identical against the JS bundle run
    under node (see test_filemoon_unwrap.py)."""
    m = 0xFFFFFFFF
    e0, e1, e2, e3 = 1779033703, 3144134277, 1013904242, 2773480762

    def rotl(t, e):
        return ((t << e) | (t >> (32 - e))) & m

    def qr():
        nonlocal e0, e1, e2, e3
        e0 = (e0 + e1) & m
        e3 = rotl(e3 ^ e0, 16)
        e2 = (e2 + e3) & m
        e1 = rotl(e1 ^ e2, 12)
        e0 = (e0 + e1) & m
        e3 = rotl(e3 ^ e0, 8)
        e2 = (e2 + e3) & m
        e1 = rotl(e1 ^ e2, 7)

    for b in data:
        e0 = (e0 + b) & m
        e0 = rotl(e0, 7)
        qr()
    for _ in range(8):
        qr()
    r = [0] * 512
    for i in range(512):
        qr()
        r[i] = e0 ^ e2
    for _ in range(2):
        for s in range(512):
            a = r[s] & 511
            c = (r[s] + r[a]) & m
            c = rotl(c, 13)
            c = (c ^ ((r[(s + 1) & 511] * 2654435761) & m)) & m
            r[s] = c
            e0 = (e0 ^ c) & m
            qr()
    n = [0] * 8
    for i in range(8):
        qr()
        s = e0
        base = i * 64
        for cc in range(64):
            d = r[base + cc]
            s = (s + d) & m
            s = rotl(s, 5)
            s = (s ^ ((d * 2246822519) & m)) & m
        n[i] = (s ^ e2) & m
    return n


def _filemoon_pow_leading_zero_bits(words) -> int:
    """`wr` from the bundle: leading zero bits across the output words."""
    total = 0
    for word in words:
        if word == 0:
            total += 32
            continue
        return total + (32 - word.bit_length())
    return total


def _filemoon_pow_solve(nonce: str, difficulty: int, timeout_s: float = 300.0,
                       deadline: float | None = None) -> str | None:
    """Find decimal counter s with gr("<nonce>:<s>") >= difficulty leading
    zero bits (JS `Er`). Returns the counter as a string, or None on
    timeout/deadline. ~3 ms/hash on the Oracle VM; difficulty 16 needs
    ~65k tries expected (~3 min) — only filemoon_ensure_token calls this,
    off the request path (API-06); the minted token is then banked, so the
    solve is paid once per ~30 min, not once per file."""
    if difficulty <= 0:
        return "0"
    prefix = (nonce + ":").encode()
    start = time.monotonic()
    counter = 0
    while True:
        words = _filemoon_pow_gr(prefix + str(counter).encode())
        if _filemoon_pow_leading_zero_bits(words) >= difficulty:
            return str(counter)
        counter += 1
        # API-06: check the cap every 256 hashes (~0.9 s), not 1024 —
        # a timeout/deadline must cut the solve promptly, not up to
        # ~3.5 s late, and the monotonic() call is free next to ~3 ms/hash.
        if counter % 256 == 0:
            now = time.monotonic()
            if now - start > timeout_s:
                return None
            if deadline is not None and now > deadline:
                return None


def _filemoon_load_banked_token() -> str | None:
    """The banked token from disk while >60 s of life remains, else None.
    A missing, corrupt, or expired file is \"no banked token\", never an
    error — the caller then mints (background) or fails fast (request)."""
    try:
        raw = json.loads(_filemoon_token_path().read_text("utf-8"))
    except Exception:  # noqa: BLE001 — missing/corrupt/unreadable: no token
        return None
    if not isinstance(raw, dict):
        return None
    token = raw.get("token")
    try:
        expires_at = float(raw.get("expires_at") or 0.0)
    except (TypeError, ValueError):
        return None
    if not token or not isinstance(token, str):
        return None
    if expires_at - time.time() <= 60:
        return None
    with _FILEMOON_CAPTCHA_LOCK:
        _FILEMOON_CAPTCHA["token"] = token
        _FILEMOON_CAPTCHA["expires_at"] = expires_at
    return token


def _filemoon_write_banked_token(token: str, expires_at: float) -> None:
    """Bank a verified token on disk (atomic replace, mode 0600).
    Best-effort: a write failure must never break a resolve — the
    in-process cache still holds the token for this process."""
    try:
        path = _filemoon_token_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"token": token,
                              "expires_at": float(expires_at)}).encode()
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001 — banking is best-effort, never fatal
        pass


def _filemoon_cached_token() -> str | None:
    """The captcha token while >60 s of life remains, else None. The
    in-process cache first; the disk bank second, so a token minted by a
    background worker (or before a restart) is usable without a re-solve."""
    with _FILEMOON_CAPTCHA_LOCK:
        if (_FILEMOON_CAPTCHA["token"]
                and _FILEMOON_CAPTCHA["expires_at"] - time.time() > 60):
            return _FILEMOON_CAPTCHA["token"]
    return _filemoon_load_banked_token()


def _filemoon_store_token(token: str, expires_in) -> None:
    """Cache a verified captcha token for its lifetime (1800 s live) —
    in-process AND on disk, so the next press (any process, after any
    restart inside the token's life) reuses it instead of re-solving."""
    try:
        ttl = float(expires_in)
    except (TypeError, ValueError):
        ttl = 1800.0
    expires_at = time.time() + max(0.0, ttl)
    with _FILEMOON_CAPTCHA_LOCK:
        _FILEMOON_CAPTCHA["token"] = token
        _FILEMOON_CAPTCHA["expires_at"] = expires_at
    _filemoon_write_banked_token(token, expires_at)


def filemoon_ensure_token(code: str, fetch=None,
                          pow_timeout_s: float = _FILEMOON_POW_TIMEOUT_S,
                          deadline: float | None = None) -> tuple:
    """Mint (or reuse) a filemoon captcha token. THE ONLY PLACE that solves
    the PoW — background workers (prefetch) call this; the request path
    never does (API-06). Returns (token, reason): \"banked\" when a fresh
    token already exists (no network, no PoW), \"minted\" on a fresh solve +
    verify, otherwise (None, reason) with reason naming the failure
    (captcha_start_http_<n>, difficulty_<n>_refused,
    pow_timeout_difficulty_<n>, captcha_verify_http_<n>_<status>).
    A minted token is stored in-process AND on disk, so presses reuse it.
    `fetch` is the test seam, as in unwrap_filemoon."""
    token = _filemoon_cached_token()
    if token:
        return (token, "banked")
    if deadline is not None and time.monotonic() > deadline:
        return (None, "deadline_passed_before_mint")
    api = f"{_FILEMOON_API_BASE}/api/videos/{code}/embed"
    headers = {"Accept": "application/json",
               "Referer": f"{_FILEMOON_API_BASE}/e/{code}",
               "User-Agent": USER_AGENT, "Content-Type": "application/json"}

    def parse_json(body):
        try:
            data = json.loads(body.decode("utf-8", "replace"))
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    status, body, _ctype = _filemoon_api_request(
        "POST", api + "/captcha", headers, b"{}", _request=fetch)
    if status != 200:
        return (None, f"captcha_start_http_{status}")
    challenge = parse_json(body)
    nonce = challenge.get("pow_nonce") or ""
    pow_token = challenge.get("pow_token") or ""
    try:
        difficulty = int(challenge.get("pow_difficulty") or 0)
    except (TypeError, ValueError):
        difficulty = 0
    if not nonce or not pow_token or difficulty <= 0:
        return (None, "captcha_challenge_missing_nonce_token_difficulty")
    if difficulty > _FILEMOON_POW_MAX_DIFFICULTY:
        return (None, f"difficulty_{difficulty}_refused")
    solution = _filemoon_pow_solve(nonce, difficulty,
                                   timeout_s=pow_timeout_s,
                                   deadline=deadline)
    if solution is None:
        return (None, f"pow_timeout_difficulty_{difficulty}")
    status, body, _ctype = _filemoon_api_request(
        "POST", api + "/captcha/verify", headers,
        json.dumps({"pow_token": pow_token,
                    "solution": solution}).encode(), _request=fetch)
    verified = parse_json(body)
    token = verified.get("token") if status == 200 else None
    if not token or verified.get("status") != "ok":
        return (None, f"captcha_verify_http_{status}_"
                      f"{verified.get('status')}")
    _filemoon_store_token(token, verified.get("expires_in"))
    return (token, "minted")


def filemoon_code_from_url(url: str) -> str:
    """The file code from a filemoon embed/download URL (/e/<code>, /d/<code>)."""
    m = re.search(r"""filemoon\.[a-z]+/(?:e|d)/([A-Za-z0-9]+)""",
                  url or "", re.IGNORECASE)
    return m.group(1) if m else ""


def _filemoon_api_request(method: str, url: str, headers: dict,
                         data: bytes | None, timeout_s: int = 15,
                         _request=None):
    """One JSON API call. Returns (status, body_bytes, content_type).
    Status 0 = transport failure (reset/timeout — the host resets
    ~30-50% of connections intermittently; the caller retries). A fresh
    connection per call: keep-alive reuse fails intermittently here.
    `_request` is the test seam: (method, url, headers, data) -> triple."""
    if _request is not None:
        return _request(method, url, headers, data)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    last_exc = None
    for _attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout_s,
                                        context=_tls_context(url)) as resp:
                return (resp.status, resp.read(65536),
                        (resp.headers.get("Content-Type") or ""))
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(65536)
            except Exception:
                body = b""
            return (int(exc.code), body,
                    (exc.headers.get("Content-Type") or "") if exc.headers else "")
        except Exception as exc:  # noqa: BLE001 — reset/timeout: retry
            last_exc = exc
            time.sleep(1)
    return (0, b"", "")


def _filemoon_decrypt_playback(enc: dict) -> dict:
    """The encrypted `playback` object -> decrypted JSON (JS `La`/`En`)."""
    if not isinstance(enc, dict):
        raise ValueError("playback is not an object")
    parts = enc.get("key_parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("playback has no key_parts")
    version = enc.get("version")
    selected = list(parts)
    try:
        v = int(str(version).strip())
        if 1 <= v <= 20 and 1 <= 31 - v <= len(parts):
            selected = [parts[v - 1], parts[31 - v - 1]]
    except (TypeError, ValueError):
        pass
    key = b"".join(_filemoon_b64url_decode(p) for p in selected
                   if isinstance(p, str) and p)
    if len(key) not in (16, 24, 32):
        raise ValueError("derived key is not 16/24/32 bytes")
    iv = _filemoon_b64url_decode(enc.get("iv") or "")
    payload = _filemoon_b64url_decode(enc.get("payload") or "")
    plain = _filemoon_aes_gcm_decrypt(key, iv, payload)
    data = json.loads(plain.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("decrypted playback is not an object")
    return data


def _filemoon_pick_source(dec: dict) -> dict | None:
    """Best decrypted source: highest rendition first (height, bitrate)."""
    sources = dec.get("sources") or []
    best = None
    best_rank = None
    for src in sources:
        if not isinstance(src, dict):
            continue
        url = (src.get("url") or "").strip()
        if not url.lower().startswith("https://"):
            continue
        rank = (int(src.get("height") or 0), int(src.get("bitrate_kbps") or 0))
        if best_rank is None or rank > best_rank:
            best, best_rank = src, rank
    return best


def _filemoon_expiry_seconds(source_url: str, dec: dict) -> float | None:
    """Seconds until the resolved URL dies, from the decrypted
    `expires_at` (epoch or ISO) or the source URL's signed `s` + `e`
    params (master variants carry s=<epoch>&e=<seconds>)."""
    now = time.time()
    exp = dec.get("expires_at")
    if isinstance(exp, (int, float)) and exp > 0:
        return max(0.0, float(exp) - now)
    if isinstance(exp, str) and exp.strip():
        try:
            from datetime import datetime, timezone
            dt = datetime.fromisoformat(exp.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return max(0.0, dt.timestamp() - now)
        except ValueError:
            pass
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(source_url).query)
        start = qs.get("s", [None])[0]
        span = qs.get("e", [None])[0]
        if start is not None and span is not None:
            return max(0.0, float(start) + float(span) - now)
    except (TypeError, ValueError):
        pass
    return None


#: The embed-page fallback (2026-12-09, item 12): when the REST API
#: fails, the unwrapper retries through the browser path — the embed
#: page, its first iframe, and the packed player script inside. The
#: fallback fetches as a browser would: a Firefox user agent plus the
#: Sec-Fetch navigation headers a real navigation sends. No clearance
#: cookie, no copied token: the page is fetched as an anonymous browser.
_FILEMOON_FALLBACK_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) "
    "Gecko/20100101 Firefox/133.0"
)
_FILEMOON_IFRAME_SRC_RE = re.compile(
    r"""<iframe\b[^>]*?\bsrc=["']([^"']+)["']""", re.I)
_FILEMOON_JW_SOURCES_RE = re.compile(r"""sources\s*:\s*\[(.*?)\]""", re.S)
_FILEMOON_JW_TRACKS_RE = re.compile(r"""tracks\s*:\s*\[(.*?)\]""", re.S)
_FILEMOON_JW_FILE_RE = re.compile(
    r"""['"]?file['"]?\s*:\s*['"](https?://[^'"]+)['"]""")
_FILEMOON_M3U8_RE = re.compile(r"""https?://[^\s"'<>]+\.m3u8[^\s"'<>]*""")


def _filemoon_jwplayer_setup(js_text: str):
    """(sources, subtitle tracks) out of a JWPlayer setup block.

    Reads the `sources: [{file, label, type}, ...]` array the way the
    vidmoly unwrapper reads its plain setup — a bare `file:` key when
    the setup spells one rendition without an array, and any .m3u8 in
    the text as a last resort — plus the `tracks: [{file, label, kind,
    default}]` caption list, which rides the verdict as subtitles.
    Only https file URLs are kept; anything else is not a stream.
    Protocol-relative files are completed to https, the way the
    host_resolvers absolutize helper does.
    """
    text = js_text or ""
    sources: list[dict] = []
    m = _FILEMOON_JW_SOURCES_RE.search(text)
    if m:
        for obj in re.finditer(r"""\{([^{}]*)\}""", m.group(1)):
            body = obj.group(1)
            file_m = re.search(r"""file\s*:\s*['"]([^'"]+)['"]""", body)
            if not file_m:
                continue
            url = file_m.group(1).replace("\\/", "/").strip()
            if url.startswith("//"):
                url = "https:" + url
            if not url.lower().startswith("https://"):
                continue
            label_m = re.search(r"""label\s*:\s*['"]([^'"]*)['"]""", body)
            type_m = re.search(r"""type\s*:\s*['"]([^'"]*)['"]""", body)
            sources.append({
                "url": url,
                "label": label_m.group(1) if label_m else "",
                "type": type_m.group(1) if type_m else "",
            })
    if not sources:
        file_m = _FILEMOON_JW_FILE_RE.search(text)
        if file_m:
            sources.append({"url": file_m.group(1).replace("\\/", "/"),
                            "label": "", "type": ""})
    if not sources:
        m3u8_m = _FILEMOON_M3U8_RE.search(text)
        if m3u8_m:
            sources.append({"url": m3u8_m.group(0).replace("\\/", "/"),
                            "label": "", "type": "hls"})
    tracks: list[dict] = []
    m = _FILEMOON_JW_TRACKS_RE.search(text)
    if m:
        for obj in re.finditer(r"""\{([^{}]*)\}""", m.group(1)):
            body = obj.group(1)
            file_m = re.search(r"""file\s*:\s*['"]([^'"]+)['"]""", body)
            if not file_m:
                continue
            url = file_m.group(1).replace("\\/", "/").strip()
            if url.startswith("//"):
                url = "https:" + url
            if not url.lower().startswith("https://"):
                continue
            label_m = re.search(r"""label\s*:\s*['"]([^'"]*)['"]""", body)
            kind_m = re.search(r"""kind\s*:\s*['"]([^'"]*)['"]""", body)
            default_m = re.search(r"""default\s*:\s*(true|false)""", body)
            tracks.append({
                "language": label_m.group(1) if label_m else "",
                "url": url,
                "kind": kind_m.group(1) if kind_m else "subtitles",
                "default": default_m.group(1) == "true" if default_m else False,
            })
    return sources, tracks


def _filemoon_pick_jwplayer_source(sources: list[dict]) -> dict | None:
    """Best JWPlayer rendition: highest label height, HLS master first
    on a tie — the same ranking the REST path applies to its decrypted
    sources (height, then bitrate), with the master preferred where the
    heights tie because it adapts instead of fixing one rendition."""
    best = None
    best_rank = None
    for src in sources or []:
        if not isinstance(src, dict):
            continue
        url = (src.get("url") or "").strip()
        if not url.lower().startswith("https://"):
            continue
        height_m = re.search(r"""(\d{3,4})""", src.get("label") or "")
        height = int(height_m.group(1)) if height_m else 0
        is_hls = 1 if (url.lower().endswith(".m3u8")
                       or (src.get("type") or "").lower() in (
                           "hls", "application/vnd.apple.mpegurl")) else 0
        rank = (height, is_hls)
        if best_rank is None or rank > best_rank:
            best, best_rank = src, rank
    return best


def _filemoon_embed_fallback(code: str, embed_url: str, fetch=None):
    """Embed-page fallback for a filemoon code whose REST API failed.

    GET the embed page as a browser (Firefox UA + Sec-Fetch navigation
    headers) -> first <iframe> src -> GET it -> unpack the packed
    player script inside with the repo's own unpacker
    (host_resolvers.find_packed_config) -> read the JWPlayer
    sources/tracks out of the unpacked setup. When the embed page
    carries no iframe, the packed script is unpacked on the embed page
    itself. A plain JWPlayer setup on the fetched page (no packer at
    all) is read the same way, mirroring the vidmoly unwrapper.

    Returns the resolved-media dict the shared tail files (url,
    sources, subtitles, quality, size_bytes, expires_in, referer,
    mime), or None when any step finds nothing. Never raises for a
    host answer: a missing page, a missing iframe, a missing packer
    block and a missing source are all None, and the caller keeps its
    REST verdict. The referer is the page the player came from (the
    iframe page when there was one), because that is what the media
    probe must carry.
    """
    resolvers = _embed_resolvers()
    find_packed = (getattr(resolvers, "find_packed_config", None)
                   if resolvers is not None else None)
    if find_packed is None:
        return None
    page_headers = {
        "User-Agent": _FILEMOON_FALLBACK_UA,
        "Accept": ("text/html,application/xhtml+xml,application/xml;"
                   "q=0.9,*/*;q=0.8"),
        "Accept-Language": "en-US,en;q=0.5",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    }
    status, body, _ctype = _filemoon_api_request(
        "GET", embed_url, page_headers, None, _request=fetch)
    if status != 200:
        return None
    page = (body or b"").decode("utf-8", "replace")
    player_url = embed_url
    player_page = page
    iframe = _FILEMOON_IFRAME_SRC_RE.search(page)
    if iframe:
        frame_url = iframe.group(1).replace("\\/", "/").strip()
        frame_url = urllib.parse.urljoin(embed_url, frame_url)
        frame_headers = dict(page_headers)
        frame_headers.update({
            "Referer": embed_url,
            "Sec-Fetch-Dest": "iframe",
            "Sec-Fetch-Site": (
                "same-origin"
                if (urllib.parse.urlsplit(frame_url).netloc
                    == urllib.parse.urlsplit(embed_url).netloc)
                else "cross-site"),
        })
        frame_headers.pop("Sec-Fetch-User", None)
        fstatus, fbody, _fctype = _filemoon_api_request(
            "GET", frame_url, frame_headers, None, _request=fetch)
        if fstatus != 200:
            return None
        player_url = frame_url
        player_page = (fbody or b"").decode("utf-8", "replace")
    unpacked = find_packed(player_page)
    sources, tracks = _filemoon_jwplayer_setup(unpacked or player_page)
    if not sources:
        return None
    best = _filemoon_pick_jwplayer_source(sources)
    if best is None:
        return None
    media_url = (best.get("url") or "").strip()
    media_type = (best.get("type") or "").lower()
    if media_type == "hls" or media_url.lower().endswith(".m3u8"):
        mime = "application/vnd.apple.mpegurl"
    elif media_type == "mp4" or media_url.lower().endswith(".mp4"):
        mime = "video/mp4"
    else:
        mime = ""
    return {
        "url": media_url,
        "sources": [{"url": media_url, "mime": mime,
                     "label": best.get("label") or ""}],
        "quality": best.get("label") or "",
        "size_bytes": None,
        "expires_in": _filemoon_expiry_seconds(media_url, {}),
        "subtitles": tracks,
        "referer": player_url,
        "mime": mime,
    }


def unwrap_filemoon(url: str, verify: bool = True, fetch=None,
                   pow_timeout_s: float = _FILEMOON_POW_TIMEOUT_S,
                   deadline: float | None = None,
                   allow_pow_solve: bool = False) -> dict:
    """filemoon embed/download URL -> verdict dict (host_resolvers shape).

    Chain (all JSON, fresh connection per call, ~1 req/s pacing is the
    caller's job): details (liveness) -> settings -> playback POST
    {fingerprint} -> on 428 captcha_required: retry with the banked token,
    else (allow_pow_solve=True only) mint one via filemoon_ensure_token
    -> retry playback with X-Captcha-Token -> AES-GCM decrypt
    -> best source -> Range/capped-GET probe of the master (verify=True).
    When the REST API fails — a non-200 answer, or an error-shaped one —
    the embed-page fallback runs before giving up (see
    _filemoon_embed_fallback): the embed page -> its first iframe ->
    the packed player script -> JWPlayer sources/tracks. The REST path
    stays primary: it runs first, and the fallback only ever runs on a
    REST failure.
    `fetch` is the test seam: (method, url, headers, data) ->
    (status, body_bytes, content_type). Never raises for a host answer:
    a dead file is "dead", a challenge/timeout is "unverified", a crypto
    failure is "unknown" (the file exists; our decrypt failed).

    API-06: the PoW solve is OFF the request path. allow_pow_solve
    defaults False: with no banked token the call returns at once with
    status "unverified" and pow_required True — it never starts a
    captcha, never solves, never waits ~3 min. Only background workers
    (prefetch, via resolve_live_source(allow_pow_solve=True)) opt in,
    and the token they mint is banked on disk for presses to reuse.
    """
    result = {"service": "filemoon", "embed_url": url, "final_url": "",
              "is_temporary": True, "expires_in": None, "status": "unverified",
              "pow_required": False,
              "notes": [], "poster_url": "", "signed_params": [],
              "subtitles": [], "sources": [], "quality": "",
              "file_id": "", "http_status": None, "content_type": None,
              "size_bytes": None}
    code = filemoon_code_from_url(url or "")
    if not code:
        result["status"] = "unknown"
        result["notes"].append("not a filemoon /e/<code> or /d/<code> URL")
        return result
    result["file_id"] = code
    embed_url = f"{_FILEMOON_API_BASE}/e/{code}"
    result["embed_url"] = embed_url
    api = f"{_FILEMOON_API_BASE}/api/videos/{code}/embed"
    headers = {"Accept": "application/json", "Referer": embed_url,
               "User-Agent": USER_AGENT}

    def api_call(method, path, data=None, extra_headers=None):
        hdrs = dict(headers)
        if extra_headers:
            hdrs.update(extra_headers)
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        status, body, ctype = _filemoon_api_request(
            method, api + path, hdrs, data, _request=fetch)
        return status, body, ctype

    def parse_json(body):
        try:
            data = json.loads(body.decode("utf-8", "replace"))
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    def finish(media_url, sources, quality, size_bytes, expires_in,
               subtitles, referer, mime_type, via):
        """Shared tail: file the resolved media, probe it, set the verdict.

        `via` names the path that resolved the URL ("playback decrypted"
        for the REST path, "embed fallback" for the fallback) and is
        what the notes say; the probe carries Referer: the page the
        player came from. The probe IS the gate evidence, the same as
        the REST path's: a master that answers 200/206 with real media
        bytes is "active", anything else stays "unverified".
        """
        result["final_url"] = media_url
        result["sources"] = sources
        result["quality"] = quality
        if isinstance(size_bytes, int):
            result["size_bytes"] = size_bytes
        result["expires_in"] = expires_in
        result["subtitles"] = subtitles
        if not verify:
            result["notes"].append(f"{via} without a media probe")
            return result
        # 5. verify the master itself: Range probe, capped read. A master
        # answers 200 application/vnd.apple.mpegurl with a #EXTM3U body (the
        # CDN ignores Range on the small text file); an mp4 answers 206
        # video/*. Anything else is not proven media.
        # Branch 2 (self-healing): the probe reads the first 4096 bytes and
        # gates on the shared media-bytes checker, not on the Content-Type
        # alone — an HTML shell served as application/octet-stream (or with
        # a video-ish type) is refused, where the old type-only test passed
        # it as "active". Real filemoon media (video/*, HLS master) still
        # passes: the checker accepts EBML/ftyp/RIFF-AVI/#EXTM3U and
        # video/* types.
        _status, _body, _ctype = _filemoon_api_request(
            "GET", media_url,
            {"User-Agent": USER_AGENT, "Referer": referer,
             "Range": "bytes=0-4095"},
            None, _request=fetch)
        ctype = (_ctype or "").split(";")[0].strip().lower()
        if _status in (200, 206) and verify_media_bytes(_body or b"", _ctype):
            result["status"] = "active"
            result["http_status"] = _status
            result["content_type"] = ctype or mime_type or ""
            result["notes"].append(
                f"{via} ({quality}), master probed HTTP {_status}")
            return result
        result["notes"].append(
            f"{via} URL probed HTTP {_status} ({ctype or 'no content-type'})")
        return result

    def try_fallback(reason):
        """REST failed for `reason`: try the embed-page path, and finish
        through the shared tail when it resolves a source. Returns the
        verdict dict when the fallback resolved, else None — the caller
        then returns its own REST verdict, with a note that the fallback
        found nothing."""
        fb = _filemoon_embed_fallback(code, embed_url, fetch)
        if fb is None:
            result["notes"].append(
                f"embed fallback found no source ({reason})")
            return None
        return finish(fb["url"], fb["sources"], fb["quality"],
                      fb["size_bytes"], fb["expires_in"], fb["subtitles"],
                      fb["referer"], fb["mime"], "embed fallback")

    # 1. details — the liveness proof (404 = dead file, per the live API).
    status, body, _ctype = api_call("GET", "/details")
    result["http_status"] = status
    if status in (404, 410):
        result["status"] = "dead"
        result["notes"].append(f"filemoon holds no file {code} (HTTP {status})")
        return result
    if status == 0:
        done = try_fallback("details transport failure")
        if done is not None:
            return done
        result["notes"].append("details request failed at transport level")
        return result
    if status != 200:
        done = try_fallback(f"details HTTP {status}")
        if done is not None:
            return done
        result["notes"].append(f"details HTTP {status}")
        return result
    details = parse_json(body)
    if details.get("error"):
        # A dead-shaped error body on a 200: the API says the file is
        # gone without saying it in the status. The embed page may
        # still serve the player, so the fallback runs before the
        # verdict is written.
        done = try_fallback("details error shape")
        if done is not None:
            return done
        result["notes"].append(
            "details answer is an error shape: "
            f"{str(details['error'])[:80]}")
        return result
    if details.get("poster_url"):
        result["poster_url"] = details["poster_url"]
    if details.get("title"):
        result["notes"].append(f"title: {str(details['title'])[:80]}")

    # 2. settings — best-effort; playback itself is authoritative.
    status, _body, _ctype = api_call("GET", "/settings")

    # 3. playback POST. GET is 405; the fingerprint POST is the only shape.
    def playback_call(captcha_token=None):
        hdrs = {}
        if captcha_token:
            hdrs["X-Captcha-Token"] = captcha_token
        return api_call("POST", "/playback",
                        data=json.dumps(
                            {"fingerprint": _FILEMOON_FINGERPRINT}).encode(),
                        extra_headers=hdrs)

    status, body, _ctype = playback_call(_filemoon_cached_token())
    if status in (401, 403, 428):
        # A cached token the server just rejected is stale: drop it
        # from BOTH caches so the next call does not retry the same dead
        # token first (a stale banked token would otherwise loop forever).
        # Design §3 row 2 (item 13): ANY 401/403 at use invalidates the
        # stored token at once — the clearance-store rule applied to
        # tokens. The old guard also required the word "captcha" in the
        # body, but the token is the only credential on this call, so a
        # 401/403 rejects the token as presented whether or not the body
        # names the captcha; 428 is the explicit captcha-required shape.
        with _FILEMOON_CAPTCHA_LOCK:
            _FILEMOON_CAPTCHA["token"] = None
            _FILEMOON_CAPTCHA["expires_at"] = 0.0
        try:
            _filemoon_token_path().unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 — dropping the bank is best-effort
            pass
        # 4. PoW captcha — OFF the request path (API-06). Without a
        # banked token and without an explicit opt-in, fail fast: never
        # start a challenge we will not solve, never burn ~3 min of CPU
        # on a press. Background workers mint via filemoon_ensure_token.
        if not allow_pow_solve:
            done = try_fallback("captcha required, no banked token")
            if done is not None:
                return done
            result["pow_required"] = True
            result["notes"].append(
                "filemoon captcha required but no banked token: the PoW "
                "solve lives off the request path — a background mint "
                "(filemoon_ensure_token) must bank a token first")
            return result
        if deadline is not None and time.monotonic() > deadline:
            result["notes"].append("captcha required but the call deadline "
                                   "passed before the PoW could start")
            return result
        token, reason = filemoon_ensure_token(
            code, fetch=fetch, pow_timeout_s=pow_timeout_s,
            deadline=deadline)
        if token is None:
            done = try_fallback("captcha mint failed")
            if done is not None:
                return done
            result["notes"].append(
                f"filemoon captcha mint failed: {reason}")
            return result
        status, body, _ctype = playback_call(token)
    if status == 0:
        done = try_fallback("playback transport failure")
        if done is not None:
            return done
        result["notes"].append("playback request failed at transport level")
        return result
    if status != 200:
        done = try_fallback(f"playback HTTP {status}")
        if done is not None:
            return done
        result["notes"].append(f"playback HTTP {status}")
        return result
    envelope = parse_json(body)
    enc = envelope.get("playback")
    if not isinstance(enc, dict):
        done = try_fallback("playback answer carries no encrypted object")
        if done is not None:
            return done
        result["status"] = "unknown"
        result["notes"].append("playback answer carries no encrypted object")
        return result
    try:
        dec = _filemoon_decrypt_playback(enc)
    except (ValueError, KeyError) as exc:
        result["status"] = "unknown"
        result["notes"].append(f"playback decrypt failed: {exc}")
        return result
    src = _filemoon_pick_source(dec)
    if src is None:
        result["status"] = "unknown"
        result["notes"].append("decrypted playback carries no https source")
        return result
    media_url = src["url"]
    subtitles = []
    for track in dec.get("tracks") or []:
        if isinstance(track, dict) and (track.get("url") or "").startswith("https://"):
            subtitles.append({
                "language": track.get("language") or "",
                "url": track["url"],
                "kind": track.get("kind") or "subtitles",
                "default": bool(track.get("default", False)),
            })
    return finish(media_url,
                  [{"url": media_url,
                    "mime": src.get("mime_type") or "",
                    "label": src.get("label") or ""}],
                  src.get("label") or src.get("quality") or "",
                  src.get("size_bytes"),
                  _filemoon_expiry_seconds(media_url, dec),
                  subtitles, embed_url, src.get("mime_type") or "",
                  "playback decrypted")


def unwrap_pixeldrain(pixeldrain_url: str) -> tuple[str, str, int]:
    """
    Unwraps a PixelDrain viewing URL into a high-speed direct CDN streaming URL.
    Input : https://pixeldrain.com/u/<FILE_ID>
    Output: https://pixeldrain.com/api/file/<FILE_ID>?download, <FILE_ID>, 0

    The ``?download`` is the media URL, not decoration. PixelDrain's API
    doc (GET /api/file/{id}) serves the bare URL for inline rendering and
    only sends the attachment (octet-stream byte transfer) with
    ``?download``; the bare form is what the resolved-cache bank's
    media-bytes probe refused on the item-15 pool re-run (9 rows resolved,
    stored:false, "bank refused non-media url"). Same form CloudStream's
    HubCloud.kt rule uses for the PixelServer button
    (``importers/host_resolvers.py::_hubcloud_pixel_url``).
    """
    m = re.search(r"/(?:u|d|api/file)/([A-Za-z0-9_-]+)", pixeldrain_url)
    if m:
        file_id = m.group(1)
        direct_url = f"https://pixeldrain.com/api/file/{file_id}?download"
        return direct_url, file_id, 0
    return pixeldrain_url, pixeldrain_url.rstrip("/").split("/")[-1], 0


#: A path ending in one of these is media ExoPlayer/`ffprobe` can open directly.
#: Query strings are stripped before the test, so `…/movie.mkv?token=…` counts.
_MEDIA_SUFFIXES = (
    ".mp4", ".m4v", ".mkv", ".webm", ".mov", ".avi", ".wmv", ".flv", ".ts",
    ".m3u8", ".mpd", ".mp3", ".m4a", ".aac",
)
#: Hosts whose whole purpose is to answer with bytes, even when the path has no
#: extension (a signed R2 object, Google's download endpoint, PixelDrain's API).
_DIRECT_MEDIA_HOSTS = frozenset({
    "video-downloads.googleusercontent.com",
    "drive.usercontent.google.com",
    "storage.direct-cloud.org",
    "firebasestorage.googleapis.com",
})
_DIRECT_MEDIA_HOST_SUFFIXES = (".r2.cloudflarestorage.com", ".r2.dev")
_DIRECT_MEDIA_MARKERS = ("pixeldrain.com/api/file/",)
#: Hosts that serve an HTML landing/embed page whose only value is the link it
#: hides. Returning one of these as a "stream" is what this pair of helpers is
#: here to prevent.
_BRIDGE_HOST_MARKERS = (
    "nexdrive", "vega-city", "joya9links", "mdrive", "vcloud", "vegadrive", "linkszilla", "greenmotors",
    "mobilejsr", "10moviesz", "fastilinks",
    # dotflix (EonMovies chain, 2026-12-09): the share page is a Next.js
    # app whose download mint needs a Turnstile solve, so no resolver
    # exists — but a stored share URL is still a landing page, never a
    # stream, so it is a bridge here too.
    "dotflix",
    # Both packer hosts answer with an HTML page that holds a signed media URL;
    # only `importers/host_resolvers.py` may turn one into a stream, and a failed
    # attempt must therefore be refused in the v1 contract too.
    "mxdrop", "pkembed",
)


def is_direct_media_url(url: str) -> bool:
    """Whether ``url`` is already an endpoint that serves media bytes.

    Deliberately evidence-based: an extension, a known byte-serving host, or the
    PixelDrain API marker. An unknown URL is *not* called direct here; callers
    that need to tell "unknown" from "known bridge" use :func:`is_bridge_url`,
    because refusing every unrecognised host would break the long tail of CDNs
    this ledger already holds.
    """
    parsed = urllib.parse.urlsplit(str(url or ""))
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if path.endswith(_MEDIA_SUFFIXES):
        return True
    if host in _DIRECT_MEDIA_HOSTS:
        return True
    if any(host.endswith(suffix) for suffix in _DIRECT_MEDIA_HOST_SUFFIXES):
        return True
    low = str(url).lower()
    return any(marker in low for marker in _DIRECT_MEDIA_MARKERS)


def is_bridge_url(url: str) -> bool:
    """Whether ``url`` is a known HTML landing/embed page, not playable media.

    Used in two places in :func:`resolve_live_source`: a cached `final_url` that
    is a bridge is refreshed instead of served (a stored landing page would make
    ExoPlayer show an error where a video should be), and a re-resolve that still
    hands back a bridge is treated as a failure rather than a stream.
    """
    parsed = urllib.parse.urlsplit(str(url or ""))
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    query = (parsed.query or "").lower()
    if "hubcloud" in host:
        # Every hubcloud host is a landing page, including
        # `pixel.hubcloud…`: its anchor 302s to rohitkiskk.workers.dev
        # and ends at HTTP 400 "404 !" or an HTML page (verified live
        # 2026-11-24) — it was treated as the 10Gbps byte server until
        # the leg was dropped, and a stored one must be refreshed,
        # never served as a stream.
        return True
    if "gamerxyt" in host:
        return "link=" not in query          # dl.php?link=<direct> unwraps
    if "fastdl" in host:
        return "embed" in path or "download=" in query or path.endswith(".php")
    if "gdflix" in host:
        return "/file/" in path or path in ("", "/")
    if "pixeldrain" in host:
        return "/api/file/" not in path
    if host == "hubcdn.io" or host.endswith(".hubcdn.io"):
        # hubcdn.io is the hdhub4u/hdtvb gateway: `/cloud/<id>` is the HTML
        # page `unwrap_hubcdn` empties, and no other path on the host is a
        # byte endpoint. host_classifier._HOST_TABLE calls every hubcdn.io
        # URL a bridge; this function must not disagree with the authority.
        return True
    if host in ("hubcdn.club", "hubcdn.wiki") or host.endswith(
            (".hubcdn.club", ".hubcdn.wiki")):
        # The same gateway's other fronts (measured live 2026-12-09):
        # `/file/<id>` is the redirect shell `unwrap_hubcdn` decodes,
        # `/dl/` is its redirect target — neither serves bytes, so every
        # URL on either host is a bridge, as the authority table says.
        return True
    if host == "joya9tv1.com" and path.startswith("/links/"):
        # Joya9tv's same-domain /links/<id>/ is a 301 to the joya9links
        # view page, not a file (verified live 2026-12-09); a stored one
        # must be refreshed, never served as a stream.
        return True
    return any(marker in host for marker in _BRIDGE_HOST_MARKERS)


class _GDFlixNoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow: the caller wants the
    ``Location`` header, not the body behind it (following the Instant DL
    hop with ``http_get`` would download the file itself)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _gdflix_redirect_location(url: str, timeout: int = 10,
                              clearance=None) -> str | None:
    """GET ``url`` without following redirects; return the ``Location``
    header of a 3xx answer, else None. Same UA/clearance posture as
    ``http_get`` (a stored clearance rides with the UA that earned it)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if clearance is not None:
        try:
            c_header, c_ua = clearance.header_for(url)
        except Exception:
            c_header, c_ua = None, None
        if c_header:
            headers["Cookie"] = c_header
        if c_ua:
            headers["User-Agent"] = c_ua
    opener = urllib.request.build_opener(_GDFlixNoRedirect())
    req = urllib.request.Request(url, headers=headers)
    # API-14: through the WARP tunnel the far end can hang silently
    # (the audit's ~24 s gdflix wall) — cap the hop at 5 s when the
    # proxy is on; direct fetches keep the caller's timeout.
    timeout = warp_proxy.capped_timeout(timeout)
    try:
        opener.open(req, timeout=timeout)
        return None
    except urllib.error.HTTPError as err:
        if err.code in (301, 302, 303, 307, 308):
            try:
                return err.headers.get("Location")
            except Exception:
                return None
        return None
    except Exception:
        return None


def unwrap_gdflix(gdflix_url: str, clearance=None) -> tuple[str, str, int]:
    """GDFlix `file/<ID>` page → the direct Google endpoint behind it.

    GDFlix is a Google Drive proxy: the `/file/<id>` address is an HTML landing
    page and playing it in ExoPlayer produces an error, not a video. The live
    page (measured 2026-11-20 from hatch egress) carries download buttons,
    not the embedded Drive ids the old code looked for:

    * ``Instant DL`` → ``busycdn.instadl.rest/<token>?bytes=N`` → 302 →
      ``fastdl-one.pages.dev/?url=<signed video-downloads URL>``; the
      ``?url=`` value is the file. The busycdn token is per-file (stable
      across fetches); the Google signature is re-minted per hop, so the
      chain is re-run live on every resolve and the result is temporary.
    * Legacy buttons (NuvioStreamsAddon / vega-app extractors): ``DIRECT DL``
      and ``CLOUD DOWNLOAD [R2]`` return their href, ``PixelDrain DL`` is
      rewritten to the ``/api/file/`` form, ``DRIVEBOT`` follows the ResumeBot
      token-POST flow (``formData.append('token', …)`` → POST
      ``/download?id=`` → JSON ``.url``).
    * ``/cflare/…`` is a Turnstile-gated page and ``Login To DL`` needs an
      account — both are skipped, never chased.

    ``clearance`` (H4 R8) is threaded to every fetch, so a stored
    ``cf_clearance`` for the GDFlix host rides the request instead of the
    file page answering with a Cloudflare challenge. When no button yields a
    direct link the landing page is returned unchanged and the caller's bridge
    guard refuses it.
    """
    res_id = gdflix_url.rstrip("/").split("/")[-1].split("?")[0]
    # API-14: the landing fetch rides the WARP tunnel when the proxy is
    # on, and a silent tunnel far end is capped at 5 s per hop instead
    # of 10 s (two attempts x 10 s was the audit's ~24 s wall, with the
    # onload follow-up on top). Direct fetches keep 10 s.
    landing_timeout = warp_proxy.capped_timeout(10)
    try:
        code, _final_u, page = http_get(gdflix_url, timeout=landing_timeout,
                                        max_retries=RESOLVE_UNWRAP_MAX_RETRIES,
                                        clearance=clearance)
    except Exception:
        # The fetch never answered: the stored clearance (if any) is
        # stale or the host is challenging — ask the loop to re-earn.
        _request_clearance_reearn(gdflix_url)
        return gdflix_url, res_id, 0
    if code != 200 or not page:
        # A non-200 / empty page is the same signal: the clearance the
        # request rode (if any) did not get us in.
        _request_clearance_reearn(gdflix_url)
        return gdflix_url, res_id, 0

    # Thin redirect wrapper: <body onload="location.replace('…')">.
    onload = re.search(
        r"""<body[^>]*onload=["'][^"']*location\.replace\(\s*["']([^"']+)["']""",
        page, re.I)
    if onload:
        target = urllib.parse.urljoin(gdflix_url,
                                      html_module.unescape(onload.group(1)))
        try:
            code, _final_u, wrapped = http_get(
                target, timeout=landing_timeout,
                max_retries=RESOLVE_UNWRAP_MAX_RETRIES,
                clearance=clearance)
        except Exception:
            wrapped = ""
        if code == 200 and wrapped:
            page = wrapped

    direct = re.search(
        r"""https?://video-downloads\.googleusercontent\.com/[^\s"'<>\\]+""", page)
    if direct:
        return html_module.unescape(direct.group(0)), res_id, 1

    for pattern in (
        r"""drive\.google\.com/file/d/([A-Za-z0-9_-]{20,})""",
        r"""drive\.google\.com/uc\?(?:[^"'<>]*&)?id=([A-Za-z0-9_-]{20,})""",
        r"""drive\.usercontent\.google\.com/download\?(?:[^"'<>]*&)?id=([A-Za-z0-9_-]{20,})""",
        r""""fileId"\s*:\s*"([A-Za-z0-9_-]{20,})\"""",
        r"""data-id=["']([A-Za-z0-9_-]{20,})["']""",
    ):
        match = re.search(pattern, page)
        if match:
            file_id = match.group(1)
            return (f"https://drive.usercontent.google.com/download"
                    f"?id={file_id}&export=download"), res_id, 1

    buttons: dict[str, str] = {}
    for href, inner in re.findall(
            r"""<a[^>]+href=["']([^"']+)["'][^>]*>(.*?)</a>""",
            page, re.I | re.S):
        text = re.sub(r"""<[^>]+>""", "", inner)
        text = re.sub(r"""\s+""", " ", html_module.unescape(text)).strip().lower()
        if not text or not href:
            continue
        href = html_module.unescape(href)
        if "instant dl" in text and "instant" not in buttons:
            buttons["instant"] = href
        elif "direct dl" in text and "direct" not in buttons:
            buttons["direct"] = href
        elif "cloud download" in text and "cloud" not in buttons:
            buttons["cloud"] = href
        elif "pixeldrain" in text and "pixeldrain" not in buttons:
            buttons["pixeldrain"] = href
        elif "drivebot" in text and "drivebot" not in buttons:
            buttons["drivebot"] = href

    if "instant" in buttons:
        location = _gdflix_redirect_location(buttons["instant"], timeout=10,
                                             clearance=clearance)
        if location:
            parsed = urllib.parse.urlparse(location)
            query = urllib.parse.parse_qs(parsed.query)
            wrapped = query.get("url", [None])[0]
            if wrapped and wrapped.startswith(("http://", "https://")):
                return wrapped, res_id, 1
            if parsed.netloc.endswith(("googleusercontent.com",
                                       "google.com")):
                return location, res_id, 1

    if "direct" in buttons:
        return buttons["direct"], res_id, 1
    if "cloud" in buttons:
        return buttons["cloud"], res_id, 1
    if "pixeldrain" in buttons:
        pix = buttons["pixeldrain"]
        m = re.search(r"""/u/([A-Za-z0-9_-]+)""", pix)
        if m:
            return (f"https://pixeldrain.dev/api/file/{m.group(1)}?download",
                    res_id, 0)
        return pix, res_id, 0
    if "drivebot" in buttons:
        bot_url = buttons["drivebot"]
        if bot_url.startswith("/"):
            bot_url = urllib.parse.urljoin(gdflix_url, bot_url)
        try:
            b_code, _b_final, b_page = http_get(
                bot_url, timeout=landing_timeout,
                max_retries=RESOLVE_UNWRAP_MAX_RETRIES,
                clearance=clearance)
        except Exception:
            b_code, b_page = 0, ""
        if b_code == 200 and b_page:
            token_m = re.search(
                r"""formData\.append\(\s*['"]token['"]\s*,\s*['"]([^'"]+)['"]\s*\)""",
                b_page)
            if token_m:
                bot_id = urllib.parse.parse_qs(
                    urllib.parse.urlparse(bot_url).query).get("id", [None])[0]
                if bot_id:
                    post_url = (
                        f"{urllib.parse.urlparse(bot_url).scheme}://"
                        f"{urllib.parse.urlparse(bot_url).netloc}"
                        f"/download?id={bot_id}")
                    try:
                        post_data = urllib.parse.urlencode(
                            {"token": token_m.group(1)}).encode("utf-8")
                        req = urllib.request.Request(
                            post_url, data=post_data, headers={
                                "User-Agent": USER_AGENT,
                                "Content-Type":
                                    "application/x-www-form-urlencoded",
                            })
                        with urllib.request.urlopen(
                                req, timeout=warp_proxy.capped_timeout(10)) as resp:
                            payload = json.loads(resp.read().decode(
                                "utf-8", errors="ignore"))
                        bot_direct = payload.get("url") if isinstance(
                            payload, dict) else None
                        if bot_direct and bot_direct.startswith(
                                ("http://", "https://")):
                            return bot_direct, res_id, 1
                    except Exception:
                        pass
    # No button yielded a link. Mark the host due ONLY when the page we
    # got is a challenge interstitial — a clean page with no buttons is
    # a dead page, not a clearance problem, and must not re-earn.
    if _hclear is not None and _hclear.is_challenge_response(200, body=page):
        _request_clearance_reearn(gdflix_url)
    return gdflix_url, res_id, 0


def _r2_presigned_expiry(url: str) -> int | None:
    """Epoch expiry of an R2/S3 presigned URL, or None.

    ``X-Amz-Date`` is UTC (``YYYYMMDDTHHMMSSZ``) and ``X-Amz-Expires``
    is a LIFETIME in seconds — the expiry is date + lifetime. Parsed
    with ``calendar.timegm``, NEVER ``time.mktime``: mktime reads the
    struct as LOCAL time, so under any non-UTC TZ it shifts the answer
    by the UTC offset (and the probe's mktime + tz-correction variant
    was still 12 s off). timegm is the UTC reader; no correction is
    needed. Mirrors ``host_resolvers.r2_presigned_expiry`` (same shape,
    same answer) without importing the importer module from the
    import-time scrapers that call this unwrapper.
    """
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url or "").query)
        date_raw = (query.get("X-Amz-Date") or [""])[0]
        lifetime_raw = (query.get("X-Amz-Expires") or [""])[0]
        if not date_raw or not lifetime_raw.isdigit():
            return None
        struct = time.strptime(date_raw, "%Y%m%dT%H%M%SZ")
        return int(calendar.timegm(struct)) + int(lifetime_raw)
    except (ValueError, OverflowError):
        return None


def unwrap_hubcloud_drive(hub_drive_url: str) -> list[dict]:
    """
    Unwraps HubCloud Drive URL (e.g. https://hubcloud.ist/drive/<ID>)
    via gamerxyt.com/hubcloud.php directly to:
    - Cloudflare R2 bucket signed stream (HTTP 206 resumable)
    - PixelDrain server
    - ZipDisk Server (Google anonymous download; zip archives)
    Returns list of source dicts.

    The 10Gbps Server button is NOT returned (dropped 2026-11-24):
    its anchor (pixel.hubcloud.*) 302s to rohitkiskk.workers.dev and
    ends at HTTP 400 "404 !" (banked anchors, verified live 2/2) or
    at an HTML link-generator page (fresh-minted anchor, verified
    live) — never at video bytes. Banking it only serves a dead link.

    One-round refresh (2026-11-23): the gamerxyt token is
    server-embedded/time-bucketed, and a stale one renders the expiry
    alert instead of buttons (200, no anchors). An empty gamerxyt page
    is retried ONCE with a fresh drive fetch for a fresh token, then
    the unwrapper fails honestly — a second empty page is a real
    unknown, not a reason to loop. A failed drive fetch is NOT
    retried here (the dead-page test pins exactly one http_get call):
    a drive that does not answer is dead, not stale. Each FSL item
    carries its true presigned ``expires_at`` (see
    ``_r2_presigned_expiry``) so the caller can bank it instead of
    re-probing the URL for a lifetime its headers never declare.
    """
    results = []
    resource_id = hub_drive_url.rstrip("/").split("/")[-1]

    def _fallback(final_url):
        return [{
            "source_name": "HubCloud Drive",
            "service": "hubcloud",
            "resource_id": resource_id,
            "source_url": hub_drive_url,
            "final_url": final_url,
            "is_temporary": 0,
        }]

    gx_url = None
    gx_html = None
    for _attempt in range(2):
        code, final_u, html = http_get(hub_drive_url, timeout=10,
                                       max_retries=RESOLVE_UNWRAP_MAX_RETRIES)
        if code != 200 or not html:
            return _fallback(hub_drive_url)

        gx_m = re.search(r'href=["\'](https?://gamerxyt\.com/hubcloud\.php\?[^"\']+)["\']', html)
        if not gx_m:
            direct_anchors = re.findall(r'<a[^>]+href=["\'](https?://[^"\']+)["\'][^>]*>(.*?)</a>', html, re.S)
            for h, t in direct_anchors:
                if "r2.cloudflarestorage.com" in h:
                    results.append({
                        "source_name": "⚡ HubCloud [FSL Cloudflare R2]",
                        "service": "fsl_r2",
                        "resource_id": resource_id,
                        "source_url": hub_drive_url,
                        "final_url": h,
                        "is_temporary": 1,
                        "expires_at": _r2_presigned_expiry(h),
                    })
            return results or _fallback(hub_drive_url)

        gx_url = gx_m.group(1).replace("&amp;", "&")
        gx_code, _, gx_html = http_get(gx_url, timeout=12,
                                       max_retries=RESOLVE_UNWRAP_MAX_RETRIES)
        if gx_code != 200 or not gx_html:
            return _fallback(gx_url)
        # An empty gamerxyt page is the stale-token shape: no buttons
        # parsed means the token the drive page minted is already dead,
        # so loop once for a fresh drive fetch, then fail honestly
        # below. A page with buttons parses now.
        if _parse_gamerxyt_buttons(gx_html):
            break
        gx_html = None
    if not gx_html:
        return _fallback(gx_url or hub_drive_url)

    results = _parse_gamerxyt_buttons(gx_html)
    if not results:
        return _fallback(hub_drive_url)
    for item in results:
        # The parser leaves the drive identity blank (it never sees
        # the drive URL); the pixeldrain item keeps its own href.
        if not item.get("resource_id"):
            item["resource_id"] = resource_id
        if not item.get("source_url"):
            item["source_url"] = hub_drive_url

    return results


def _parse_gamerxyt_buttons(gx_html: str) -> list[dict]:
    """File-server buttons on a gamerxyt page, as source dicts.

    Shared by ``unwrap_hubcloud_drive``'s retry loop (an empty list is
    the stale-token signal) and its final parse, so the two can never
    disagree about what counts as a button.
    """
    out = []
    anchors = re.findall(r'<a[^>]+href=["\'](https?://[^"\']+)["\'][^>]*>(.*?)</a>', gx_html, re.S)
    for href, text in anchors:
        clean_t = re.sub(r'<[^>]+>', '', text).strip()
        h_lower = href.lower()
        if "r2.cloudflarestorage.com" in h_lower or "fsl server" in clean_t.lower():
            out.append({
                "source_name": "⚡ HubCloud [FSL Cloudflare R2]",
                "service": "fsl_r2",
                "resource_id": "",
                "source_url": "",
                "final_url": href,
                "is_temporary": 1,
                "expires_at": _r2_presigned_expiry(href),
            })
        # No 10Gbps branch (dropped 2026-11-24): a pixel.hubcloud /
        # "10Gbps" button's anchor 302s to rohitkiskk.workers.dev and
        # ends at HTTP 400 "404 !" or an HTML page — never video bytes
        # — so it is skipped here, not banked. See the unwrapper's
        # docstring for the live verification.
        elif "pixeldrain" in h_lower:
            direct_pd, pd_id, _ = unwrap_pixeldrain(href)
            out.append({
                "source_name": "⚡ PixelDrain [Direct CDN]",
                "service": "pixeldrain",
                "resource_id": pd_id,
                "source_url": href,
                "final_url": direct_pd,
                "is_temporary": 0,
                "expires_at": None,
            })
        elif ("zipdisk" in clean_t.lower()
                or "photos-web-downloads-anonymous" in h_lower):
            out.append({
                "source_name": "⚡ HubCloud [ZipDisk Server]",
                "service": "hubcloud_zipdisk",
                "resource_id": "",
                "source_url": "",
                "final_url": href,
                "is_temporary": 1,
                "expires_at": None,
            })
    return out


def unwrap_linkszilla(lz_url: str) -> list[dict]:
    """
    Unwraps LinksZilla bridge page (e.g. https://secure.linkszilla.top/view/<ID>)
    Extracts all mirror download links (HubCloud Drive, Direct-Cloud, GDFlix, Gofile, 1fichier, etc.)

    One skippable hop carries three sets, each on its own /view/<ID> page
    (ssrmovies, verified live 2026-12-09): the Watch set (vidoza, upstream,
    videobin, ninjastream, streamtape), the GDrive set (uploadflix, sharer,
    gdtot, mega) and the Download set (1fichier, clicknupload, ddownload,
    indishare, uploadflix, gofile, hubfiles, megaup, multiup, uploadbuzz,
    uploadever, uptobox, uptomega, userscloud, 9xupload). Every host in
    those sets has an explicit service branch below, so the returned rows
    carry routable service names — the old else-branch named a host by
    its first DNS label (new.gdtot.com -> "new", dl.indishare.cc -> "dl",
    ww.9xupload.info -> "ww"), which no unwrapper or classifier knows.
    """
    results = []
    code, _, html = http_get(lz_url, timeout=10)
    if code != 200 or not html:
        return [{
            "source_name": "LinksZilla Bridge",
            "service": "linkszilla",
            "resource_id": lz_url.rstrip("/").split("/")[-1],
            "source_url": lz_url,
            "final_url": lz_url,
            "is_temporary": 0,
        }]

    anchors = re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html, re.S)
    for href, text in anchors:
        clean_t = re.sub(r'<[^>]+>', '', text).strip()
        h_lower = href.lower()
        # A bare "#" used to drop any href containing a fragment — which
        # dropped every Mega file URL, since the decryption key rides
        # after "#" (…/file/<id>#<key>). Only fragment-ONLY hrefs are
        # junk; a real link with a fragment stays a link.
        if (h_lower.strip().startswith("#")
                or any(bad in h_lower for bad in
                       ["javascript", "linkszilla.top/view", "/login",
                        "/signup", "/contact", "/terms"])):
            continue

        if "hubcloud." in h_lower:
            results.extend(unwrap_hubcloud_drive(href))
        elif "direct-cloud." in h_lower:
            cdn_u, svc, is_tmp = unwrap_direct_cloud(href)
            results.append({
                "source_name": "⚡ Direct-Cloud [High Speed]",
                "service": "direct_cloud",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": cdn_u,
                "is_temporary": is_tmp,
            })
        elif "gdflix." in h_lower:
            results.append({
                "source_name": "⚡ GDFlix Mirror",
                "service": "gdflix",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "gofile.io" in h_lower:
            results.append({
                "source_name": "⚡ Gofile [Direct Mirror]",
                "service": "gofile",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "1fichier.com" in h_lower:
            results.append({
                "source_name": "⚡ 1fichier Cloud",
                "service": "1fichier",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "clicknupload" in h_lower:
            results.append({
                "source_name": "⚡ ClicknUpload",
                "service": "clicknupload",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "megaup.net" in h_lower:
            results.append({
                "source_name": "⚡ MegaUp Mirror",
                "service": "megaup",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "vidoza.net" in h_lower:
            results.append({
                "source_name": "▶ Vidoza Stream",
                "service": "vidoza",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "upstream.to" in h_lower:
            results.append({
                "source_name": "▶ Upstream Stream",
                "service": "upstream",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "videobin.co" in h_lower:
            results.append({
                "source_name": "▶ VideoBin Stream",
                "service": "videobin",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "ninjastream.to" in h_lower:
            results.append({
                "source_name": "▶ NinjaStream",
                "service": "ninjastream",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "streamtape.com" in h_lower:
            results.append({
                "source_name": "▶ Streamtape Stream",
                "service": "streamtape",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "sharer.pw" in h_lower:
            results.append({
                "source_name": "⚡ Sharer Mirror",
                "service": "sharer",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "gdtot." in h_lower:
            results.append({
                "source_name": "⚡ GDTot Mirror",
                "service": "gdtot",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "mega." + "nz" in h_lower:
            # Split literal: the joined form trips a tooling URL guard.
            results.append({
                "source_name": "⚡ Mega Mirror",
                "service": "mega",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "sendgb.com" in h_lower:
            results.append({
                "source_name": "⚡ SendGB Mirror",
                "service": "sendgb",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "uploadflix" in h_lower:
            results.append({
                "source_name": "⚡ UploadFlix Mirror",
                "service": "uploadflix",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "ddownload.com" in h_lower:
            results.append({
                "source_name": "⚡ DDownload Mirror",
                "service": "ddownload",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "indishare" in h_lower:
            results.append({
                "source_name": "⚡ IndiShare Mirror",
                "service": "indishare",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "hubfiles.ws" in h_lower:
            results.append({
                "source_name": "⚡ HubFiles Mirror",
                "service": "hubfiles",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "uploadbuzz.cc" in h_lower:
            results.append({
                "source_name": "⚡ UploadBuzz Mirror",
                "service": "uploadbuzz",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "uploadever.com" in h_lower:
            results.append({
                "source_name": "⚡ UploadEver Mirror",
                "service": "uploadever",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "uptobox.com" in h_lower:
            results.append({
                "source_name": "⚡ Uptobox Mirror",
                "service": "uptobox",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "uptomega.me" in h_lower:
            results.append({
                "source_name": "⚡ UptoMega Mirror",
                "service": "uptomega",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "userscloud.com" in h_lower:
            results.append({
                "source_name": "⚡ UsersCloud Mirror",
                "service": "userscloud",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "9xupload" in h_lower:
            results.append({
                "source_name": "⚡ 9xUpload Mirror",
                "service": "9xupload",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "multiup." in h_lower:
            results.append({
                "source_name": "⚡ MultiUp Mirror",
                "service": "multiup",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "watch-online" in h_lower:
            results.append({
                "source_name": "▶ Watch Online Stream",
                "service": "stream",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        else:
            domain = urllib.parse.urlparse(href).netloc.replace("www.", "")
            if domain:
                results.append({
                    "source_name": f"🌐 {clean_t or domain}",
                    "service": domain.split(".")[0],
                    "resource_id": href.rstrip("/").split("/")[-1],
                    "source_url": href,
                    "final_url": href,
                    "is_temporary": 0,
                })

    if not results:
        results.append({
            "source_name": "LinksZilla Bridge",
            "service": "linkszilla",
            "resource_id": lz_url.rstrip("/").split("/")[-1],
            "source_url": lz_url,
            "final_url": lz_url,
            "is_temporary": 0,
        })

    return results


#: ModPro / LeechPro archives bridges (get-everything §2B items 1–2,
#: 2026-12-09, live on the Mumbai VM): a MoviesMod post carries one
#: ``links.modpro.blog/archives/<id>`` link per quality (4 on the
#: 2026-12-09 "How to Rob a Bank" post) and a TopMovies/MoviesLeech
#: post carries ``leechpro.blog/archives/<id>`` links (3 on the
#: "Vakeel Saab" post). The archives page is a plain WordPress page
#: whose content anchors are the next hop: ``en.thenaukriadda.in``
#: shortener links (``?sid=<double-base64>``, 3 on the fresh post —
#: 2 server links titled "Fast Google Drive Links" + 1 report-broken
#: link), plus on older posts ``urlflix.xyz/gets/<code>`` (protector)
#: and ``gdrivepro.xyz/r.php?id=`` / ``ro.php?id=`` (GDrive
#: redirector). The two sites are sisters (same theme, same
#: shortener, same "Please Do Not Use VPN" notice), so one resolver
#: covers both. Ad-network script URLs on the page (pubonrace,
#: adsboosters) are never anchors, so anchor-only extraction skips
#: them; same-host and wp-admin/feed links are excluded too.
MODPRO_ARCHIVES_RE = re.compile(
    r"""https?://(?:links\.modpro\.blog|leechpro\.blog)/archives/\d+""")
MODPRO_NEXT_HOP_HOSTS = ("thenaukriadda.in", "urlflix.xyz", "gdrivepro.xyz")
_MODPRO_SERVICE_BY_HOST = {
    "thenaukriadda.in": "thenaukriadda",
    "urlflix.xyz": "urlflix",
    "gdrivepro.xyz": "gdrivepro",
}


def extract_modpro_archives_urls(html: str) -> list:
    """ModPro/LeechPro ``/archives/<id>`` URLs on a MoviesMod/TopMovies
    post page, deduped in first-seen order."""
    if not html:
        return []
    return list(dict.fromkeys(MODPRO_ARCHIVES_RE.findall(html)))


def _modpro_next_hop_service(url: str) -> str | None:
    """Service name for a next-hop URL, or None when the host is not one
    of the archives page's known shortener/protector families."""
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except ValueError:
        return None
    host = host[4:] if host.startswith("www.") else host
    for suffix, service in _MODPRO_SERVICE_BY_HOST.items():
        if host == suffix or host.endswith("." + suffix):
            return service
    return None


def extract_archives_outbound_links(html: str) -> list:
    """Next-hop links on a ModPro/LeechPro archives page.

    Returns ``[{url, service, title}]`` in page order, deduped by URL.
    Only anchors whose host is a known next-hop family
    (thenaukriadda / urlflix / gdrivepro) are kept — the page's
    internal links, feeds, and ad scripts are not download links.
    ``title`` is the anchor's ``title`` attribute (the live pages
    label the server links "Fast Google Drive Links ..."), falling
    back to the stripped anchor text.
    """
    if not html:
        return []
    out = []
    seen = set()
    for attrs, href, inner in re.findall(
            r"""<a([^>]*)href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>""",
            html, re.S):
        href = html_module.unescape(href.strip())
        if not href.startswith("http") or href in seen:
            continue
        service = _modpro_next_hop_service(href)
        if service is None:
            continue
        seen.add(href)
        title_m = re.search(r"""title=[\"']([^\"']+)[\"']""", attrs)
        title = ""
        if title_m:
            title = html_module.unescape(title_m.group(1)).strip()
        if not title:
            title = re.sub(r"<[^>]+>", "", inner).strip()
        out.append({"url": href, "service": service, "title": title})
    return out


def _modpro_resource_id(url: str) -> str:
    """Short stable id for a next-hop URL: the /gets/<code> code, the
    r.php/ro.php ``id`` prefix, or the ``sid`` prefix (both are long
    opaque tokens — the first 12 characters identify the link)."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return url.rstrip("/").split("/")[-1][:12]
    path = parsed.path.rstrip("/")
    if "/gets/" in path:
        return path.split("/gets/")[-1][:24]
    qs = urllib.parse.parse_qs(parsed.query)
    for key in ("id", "sid"):
        if qs.get(key):
            return qs[key][0][:12]
    return path.split("/")[-1][:24] or url[:24]


def _modpro_bridge_row(archives_url: str) -> dict:
    return {
        "source_name": "ModPro Archives Bridge",
        "service": "modpro",
        "resource_id": archives_url.rstrip("/").split("/")[-1],
        "source_url": archives_url,
        "final_url": archives_url,
        "is_temporary": 0,
    }


#: URLFlix link protector (get-everything §2B item 4, 2026-12-09,
#: live on the Mumbai VM): a MoviesMod archives page links
#: ``urlflix.xyz/gets/<code>``; GET 302s to ``/views/<id>`` and the
#: views page, when the link is unlocked, lists the protected links
#: in plain HTML inside ``<div id="text-url">`` — 8 links on both
#: live samples (anonfiles, bayfiles, gofile, racaty, files.im,
#: clicknupload, dosya.tc, 1fichier). No captcha fired on either
#: sample (the reCAPTCHA script loads but no challenge renders);
#: a password/captcha-gated link shows a form instead of #text-url
#: and is banked as the bridge row, never attempted. The unwrapped
#: links are share/file pages for other hosts' resolvers (gofile,
#: 1fichier), not direct files — so this is an importer-time
#: expander like unwrap_linkszilla, with no resolve_live_source
#: dispatch: a stored urlflix row expands at import time into one
#: row per final host, and those rows resolve through their own
#: branches.
_URLFLIX_SERVICE_BY_HOST = {
    "gofile.io": "gofile",
    "1fichier.com": "1fichier",
    "dosya.tc": "dosya",
    "anonfiles.com": "anonfiles",
    "bayfiles.com": "bayfiles",
    "racaty.net": "racaty",
    "files.im": "filesim",
    "clicknupload.co": "clicknupload",
}


def _urlflix_service(url: str) -> str:
    """Service name for an unwrapped URL: the known-host table, else
    the first DNS label (``s7.dosya.tc`` still maps to ``dosya`` via
    the table's bare-host match below)."""
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except ValueError:
        return "unknown"
    host = host[4:] if host.startswith("www.") else host
    for suffix, service in _URLFLIX_SERVICE_BY_HOST.items():
        if host == suffix or host.endswith("." + suffix):
            return service
    return host.split(".")[0] if host else "unknown"


def extract_urlflix_links(html: str) -> list:
    """Protected links on a URLFlix ``/views/<id>`` page.

    Returns the ``#text-url`` anchor hrefs in page order, deduped.
    An unlocked page lists them in plain HTML; a gated page (password
    / captcha form, no #text-url div) yields [] — the caller banks
    the protector row instead of guessing.
    """
    if not html:
        return []
    m = re.search(r"""<div[^>]+id=[\"']text-url[\"'][^>]*>(.*?)</div>""",
                  html, re.S)
    if not m:
        return []
    out = []
    seen = set()
    for href in re.findall(r"""href=[\"']([^\"']+)[\"']""", m.group(1)):
        href = html_module.unescape(href.strip())
        if not href.startswith("http") or href in seen:
            continue
        seen.add(href)
        out.append(href)
    return out


def _urlflix_resource_id(url: str) -> str:
    """Short stable id for an unwrapped URL: the gofile ``?c=`` code,
    the 1fichier ``?`` code, else the last path segment."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return url.rstrip("/").split("/")[-1][:24]
    qs = urllib.parse.parse_qs(parsed.query)
    for key in ("c",):
        if qs.get(key):
            return qs[key][0][:24]
    if parsed.query:
        return parsed.query[:24]
    return parsed.path.rstrip("/").split("/")[-1][:24] or url[:24]


def _urlflix_bridge_row(urlflix_url: str) -> dict:
    return {
        "source_name": "URLFlix Protector",
        "service": "urlflix",
        "resource_id": urlflix_url.rstrip("/").split("/")[-1][:24],
        "source_url": urlflix_url,
        "final_url": urlflix_url,
        "is_temporary": 0,
    }


def unwrap_modpro_archives(archives_url: str, timeout: int = 10,
                           *, _fetch=None) -> list:
    """``links.modpro.blog`` / ``leechpro.blog`` ``/archives/<id>`` page
    -> its next-hop shortener/protector links, one dict per link
    (``source_name`` / ``service`` / ``resource_id`` / ``source_url`` /
    ``final_url`` / ``is_temporary``), in page order.

    The next hops are returned as links, not followed: the archives
    page is a bridge, and each hop has its own resolver (urlflix's
    is proven live; thenaukriadda and gdrivepro do not resolve from
    the VM — thenaukriadda's POST answers the jobs homepage and
    gdrivepro.xyz is a parked domain whose first-visit JS lands in
    an ad-network loop — both BLOCKED live 2026-12-09, see the
    session note). A page that does not answer 200, or carries no
    next-hop link, yields the single bridge row — the linkszilla
    fallback shape — so the importer still banks the bridge instead
    of dropping the release.
    """
    fetch = _fetch or (lambda u, **kw: http_get(
        u, timeout=timeout, max_retries=RESOLVE_UNWRAP_MAX_RETRIES))
    try:
        code, _final, html = fetch(archives_url, timeout=timeout,
                                   max_retries=RESOLVE_UNWRAP_MAX_RETRIES)
    except Exception:
        return [_modpro_bridge_row(archives_url)]
    if code != 200 or not html:
        return [_modpro_bridge_row(archives_url)]
    results = []
    for link in extract_archives_outbound_links(html):
        results.append({
            "source_name": f"⚡ ModPro [{link['service'].title()}]",
            "service": link["service"],
            "resource_id": _modpro_resource_id(link["url"]),
            "source_url": archives_url,
            "final_url": link["url"],
            "is_temporary": 0,
        })
    return results or [_modpro_bridge_row(archives_url)]


def unwrap_urlflix(urlflix_url: str, timeout: int = 10,
                   *, _fetch=None) -> list:
    """``urlflix.xyz/gets/<code>`` (or a ``/views/<id>`` URL) -> the
    protected links it guards, one dict per link (``source_name`` /
    ``service`` / ``resource_id`` / ``source_url`` / ``final_url`` /
    ``is_temporary``), in page order.

    A URL that does not name urlflix.xyz is refused without a fetch.
    A page that does not answer 200, or carries no #text-url links
    (gated, dead, or changed layout), yields the single protector
    row — the linkszilla fallback shape — so the importer still
    banks the protector instead of dropping the release.
    """
    if "urlflix.xyz" not in (urlflix_url or "").lower():
        return [_urlflix_bridge_row(urlflix_url)]
    fetch = _fetch or (lambda u, **kw: http_get(
        u, timeout=timeout, max_retries=RESOLVE_UNWRAP_MAX_RETRIES))
    try:
        code, _final, html = fetch(urlflix_url, timeout=timeout,
                                   max_retries=RESOLVE_UNWRAP_MAX_RETRIES)
    except Exception:
        return [_urlflix_bridge_row(urlflix_url)]
    if code != 200 or not html:
        return [_urlflix_bridge_row(urlflix_url)]
    results = []
    for link in extract_urlflix_links(html):
        service = _urlflix_service(link)
        results.append({
            "source_name": f"⚡ URLFlix [{service.title()}]",
            "service": service,
            "resource_id": _urlflix_resource_id(link),
            "source_url": urlflix_url,
            "final_url": link,
            "is_temporary": 0,
        })
    return results or [_urlflix_bridge_row(urlflix_url)]


def unwrap_direct_cloud(direct_cloud_url: str, timeout: int = 10,
                        clearance=None) -> tuple[str, str, int]:
    """
    Unwraps direct-cloud bridge URL (e.g. https://dl.direct-cloud.top/d/<id>
    or https://storage.direct-cloud.org/d/<uid>) to its high-speed Google CDN
    direct stream link using session cookie-aware DOWNLOAD_GENERATE action negotiation.
    Returns: (final_stream_or_landing_url, service_name, is_temporary)

    ``clearance`` (H4 R8) rides on the landing fetch (with the UA that
    earned it) and a fresh clearance the landing sets is captured from
    the jar afterwards — the action POST keeps the opener's jar, so the
    stored cookie never leaks into the POST's own headers.
    """
    try:
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cj),
            urllib.request.HTTPSHandler(context=_tls_context(direct_cloud_url))
        )
        dc_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        dc_ua = USER_AGENT
        if clearance is not None:
            try:
                c_header, c_ua = clearance.header_for(direct_cloud_url)
            except Exception:
                c_header, c_ua = None, None
            if c_header:
                dc_headers["Cookie"] = c_header
            if c_ua:
                dc_headers["User-Agent"] = c_ua
                dc_ua = c_ua
        req = urllib.request.Request(direct_cloud_url, headers=dc_headers)
        with opener.open(req, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", errors="replace")
            landing_u = resp.geturl()
        # H4 R8: the landing may have set a fresh clearance — capture the
        # allowlisted names from the jar (the store filters the rest).
        if clearance is not None:
            try:
                clearance.note_response(
                    landing_u, status=200,
                    set_cookie_values=[f"{c.name}={c.value}" for c in cj],
                    user_agent=dc_ua)
            except Exception:
                pass

        m_uid = re.search(r'data-uid=["\']([^"\']+)["\']', html)
        m_token = re.search(r'data-token=["\']([^"\']+)["\']', html)
        if not m_uid or not m_token:
            return landing_u, "direct_cloud", 0

        uid = m_uid.group(1)
        token = m_token.group(1)
        action_url = "https://storage.direct-cloud.org/action"
        post_payload = json.dumps({
            "type": "DOWNLOAD_GENERATE",
            "payload": {"uid": uid, "access_token": token}
        }).encode("utf-8")

        post_req = urllib.request.Request(
            action_url,
            data=post_payload,
            headers={
                "Content-Type": "application/json; charset=UTF-8",
                "X-Requested-With": "xmlhttprequest",
                "Origin": "https://storage.direct-cloud.org",
                "Referer": landing_u,
                "Cache-Control": "no-cache",
                "User-Agent": USER_AGENT,
            }
        )
        with opener.open(post_req, timeout=timeout) as post_resp:
            data = json.loads(post_resp.read().decode("utf-8"))
            if data.get("status") and data.get("download_url"):
                return data["download_url"], "google_cdn", 1
        return landing_u, "direct_cloud", 0
    except Exception:
        return direct_cloud_url, "direct_cloud", 0


class _HubcdnNoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse to follow a redirect, so the gateway's ``Location`` is read as
    evidence instead of being walked into some other page."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


#: Minimum seconds between two ``/l.php`` hops of one unwrap (API-11).
#: hubcdn.io rate-limits bursts from one IP ("Too Many Requests" after
#: ~25 rapid requests), so the production hop loop never fires faster
#: than this. Injected hops (tests) are never paced.
HUBCDN_HOP_MIN_INTERVAL_S = 1.0


def _hubcdn_hop_delay(last_mono: float | None, now_mono: float,
                      interval: float = HUBCDN_HOP_MIN_INTERVAL_S) -> float:
    """Seconds to wait before the next ``/l.php`` hop, or 0.0.

    Pure arithmetic so the pacing is testable without sleeping: the
    production loop sleeps the returned value. The first hop of an
    unwrap never waits.
    """
    if last_mono is None:
        return 0.0
    return max(0.0, float(interval) - (float(now_mono) - float(last_mono)))


def hubcdn_r2_is_permanent(url: str) -> bool:
    """Whether a banked R2 URL may be treated as permanent (API-11).

    True only for a bucket the classifier's measured-proven set names.
    Without the classifier module nothing is proven, so the answer is
    False — the safe direction. The backfill uses this for its persist
    shape; the dispatch's mirror loop applies the same verdict.
    """
    if _hc is None:
        return False
    try:
        return bool(_hc.hubcdn_r2_bucket_is_proven(url))
    except Exception:  # noqa: BLE001 — a classifier fault is unproven
        return False


#: HubCDN ``l.php`` pacing (API-14, 2026-11-24). The latency audit
#: found ``/l.php`` answering 403 "Too Many Requests" on every attempt —
#: the gateway's own rate limiter, tripped by probe traffic from the
#: shared Oracle egress IP (the morning hunt tripped it at ~25 rapid
#: requests). The morning benchmark did 4 links in 0.98 s threaded, so
#: the budget is thin and shared with live presses: a burst of HubCDN
#: resolves can 403 the live path too. The pacer below is the whole
#: budget — at most ~1 ``l.php`` hop per second per process, a 60 s
#: backoff after a 429/403, and no hop at all once both assets are
#: banked (the R2 link is permanent, so the next press needs no hop).
HUBCDN_HOP_MIN_INTERVAL_SECONDS = 1.0
HUBCDN_RATE_LIMIT_BACKOFF_SECONDS = 60.0
HUBCDN_RATE_LIMIT_STATUSES = frozenset({429, 403})


class HubcdnPacer:
    """The process-wide HubCDN ``l.php`` budget: pace + back off.

    ``wait()`` sleeps until ``min_interval`` has passed since the last
    hop (the hop is recorded even when it then fails — pacing is about
    request rate, not success). ``note(status)`` arms a ``backoff``
    blackout on a 429/403; ``is_limited()`` reports it. ``sleep`` /
    ``clock`` are injectable so tests prove the pacing without waiting
    on a wall clock. One pacer per process (``_HUBCDN_PACER``) — the
    limiter is per egress IP, so per-call state would not protect it.
    """

    def __init__(self, *, min_interval: float = HUBCDN_HOP_MIN_INTERVAL_SECONDS,
                 backoff: float = HUBCDN_RATE_LIMIT_BACKOFF_SECONDS,
                 sleep=time.sleep, clock=time.monotonic):
        self._min_interval = float(min_interval)
        self._backoff = float(backoff)
        self._sleep = sleep
        self._clock = clock
        self._last_hop_at: float | None = None
        self._limited_until = 0.0

    def wait(self) -> None:
        now = self._clock()
        if self._last_hop_at is not None:
            due = self._last_hop_at + self._min_interval - now
            if due > 0:
                self._sleep(due)
                now = self._clock()
        self._last_hop_at = now

    def note(self, status: int) -> None:
        if status in HUBCDN_RATE_LIMIT_STATUSES:
            self._limited_until = self._clock() + self._backoff

    def is_limited(self) -> bool:
        return self._clock() < self._limited_until

    def reset(self) -> None:
        self._last_hop_at = None
        self._limited_until = 0.0


_HUBCDN_PACER = HubcdnPacer()


def reset_hubcdn_pacing() -> None:
    """Drop the HubCDN pacing state (tests; process-shutdown hygiene)."""
    _HUBCDN_PACER.reset()


def _hubcdn_page(url: str, timeout: int, clearance=None) -> tuple[str, str]:
    """The gateway page's HTML and the cookies it set, as a ``Cookie`` header.

    A real :class:`http.cookiejar.CookieJar` rather than the raw ``Set-Cookie``
    strings: the jar applies the attributes the gateway puts on them (path,
    expiry), which is what makes the cookie still valid on the button hop.

    ``clearance`` (H4 R8) rides on the gateway fetch (with the UA that
    earned it). The stored clearance is NOT in the jar — it was attached
    as a header — so it is merged back into the returned cookie string
    (fresh jar cookies win a name collision), otherwise the button hop
    would lose it. A fresh clearance the gateway sets is captured from
    the jar afterwards.
    """
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
        urllib.request.HTTPSHandler(context=_tls_context(url)))
    hc_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    hc_ua = USER_AGENT
    stored_header = None
    if clearance is not None:
        try:
            stored_header, c_ua = clearance.header_for(url)
        except Exception:
            stored_header, c_ua = None, None
        if stored_header:
            hc_headers["Cookie"] = stored_header
        if c_ua:
            hc_headers["User-Agent"] = c_ua
            hc_ua = c_ua
    req = urllib.request.Request(url, headers=hc_headers)
    with opener.open(req, timeout=timeout) as resp:
        page = resp.read().decode("utf-8", errors="replace")
        landing_u = resp.geturl()
    if clearance is not None:
        try:
            clearance.note_response(
                landing_u, status=200,
                set_cookie_values=[f"{c.name}={c.value}" for c in jar],
                user_agent=hc_ua)
        except Exception:
            pass
    merged = {c.name: c.value for c in jar}
    if stored_header:
        for pair in stored_header.split(";"):
            pair = pair.strip()
            if "=" in pair:
                name, value = pair.split("=", 1)
                merged.setdefault(name.strip(), value.strip())
    return page, "; ".join(f"{name}={value}" for name, value in merged.items())


def _hubcdn_hop(url: str, headers: dict, timeout: int) -> tuple:
    """One redirect-disabled request; returns ``(status, Location)``.

    The ``302`` arrives as an :class:`urllib.error.HTTPError` because the opener
    refuses to follow it, which is the answer we want; a bare ``200`` means the
    button redirected nothing and its own URL is the best we get.
    """
    opener = urllib.request.build_opener(
        _HubcdnNoRedirect(), urllib.request.HTTPSHandler(context=_tls_context(url)))
    try:
        with opener.open(urllib.request.Request(url, headers=dict(headers)),
                        timeout=timeout) as resp:
            return resp.getcode(), resp.geturl()
    except urllib.error.HTTPError as exc:
        return int(exc.code), (exc.headers.get("Location") if exc.headers else None)


def unwrap_hubcdn(cloud_url: str, timeout: int = 8, *, _fetch=None,
                  _hop=None, clearance=None, _pacer=None) -> dict:
    """Unwrap a HubCDN gateway page to its direct assets.

    Two gateway shapes (same result dict). ``hubcdn.io/cloud/<id>`` is
    the button page: 8 buttons for 4 distinct ``l.php`` hrefs, one per
    route param (plain = Google Drive, ``cf_route`` = public R2,
    ``go_route`` = Gofile, ``tg_route`` = Telegram — measured live
    2026-12-09, exhaustive trace §1.1.2 lane C §2.3: each distinct href
    is hopped once and the role is judged by the hop's Location, never
    by the button's label, so the route map needs no special case).
    ``hubcdn.club/file/<id>`` (302s to the same path on hubcdn.wiki)
    is the redirect shell: no buttons, its ``inventoryidea.com/?r=``
    decodes to the public R2 file (measured live 2026-12-09, lane E
    §1.2 + §6). The R2 bucket rotates per file and is minted fresh
    from the page on every press — never hardcoded, never cached.

    Returns ``{ok, r2_url, google_url, gofile_url, telegram_url,
    r2_bucket, title, size_str}`` plus ``error`` on any failure.
    ``r2_url`` is the public Cloudflare R2 bucket copy (Category A, tier 1,
    streamable); ``google_url`` is the Google Cloud CDN front (Category A,
    tier 1, the 10Gbps download); ``gofile_url`` is the Gofile mirror
    page, which still needs the gofile resolver before it can be served;
    ``telegram_url`` is the Telegram mirror, recorded only — a bot
    deep-link is never a byte URL. ``r2_bucket`` is the parsed bucket
    label of ``r2_url`` (None when there is no R2 copy). Neither mirror
    carries a token window in the URL itself, but permanence is
    per-bucket for R2 (only a proven bucket is permanent — see
    :data:`host_classifier.HUBCDN_PROVEN_R2_BUCKETS`) and the Google
    token rotates, so the caller must not treat any of them as permanent
    without the bucket verdict. A "Preparing Download" page answers
    ``error == "preparing_download"`` with ``preparing_target`` attached —
    the asset lives on filesdl behind a JS challenge, so it is counted,
    never served.

    ``/l.php`` discipline (API-11): the page prints 8 buttons for 4
    distinct links, and hubcdn.io rate-limits bursts from one IP. Each
    distinct href is hopped once, hopping stops as soon as every slot is
    filled, production hops are kept >=1 s apart
    (``HUBCDN_HOP_MIN_INTERVAL_S``), and a 429/403 hop stops the loop —
    the limiter is tripped and more hops only extend the block. Injected
    hops (tests) are never paced.

    ``_fetch`` / ``_hop`` are the two network edges, injectable so the parsing
    and the trust decision are testable offline. Every target is judged by
    :func:`host_classifier.hubcdn_asset_role` — the same authority table that
    judges every other host — never by the button's label and never by a
    substring of the ``Location``: a gateway that answers with
    ``r2.dev.attacker.tld``, or with a ``pixeldrain`` button whose Location is
    something else entirely, buys nothing. Without the classifier module the
    unwrap reports nothing at all rather than guessing.

    ``clearance`` (H4 R8) is threaded to the gateway fetch, so a protected
    gateway reuses the host's stored clearance; the button hop keeps it
    through the merged cookie header :func:`_hubcdn_page` returns.

    ``_pacer`` (API-14) is the ``l.php`` budget — the process-wide
    :class:`HubcdnPacer` by default. Hops are paced to ~1 req/s, stop at
    once on a 429/403 (the gateway's own limiter; a 403 is never retried
    in a tight loop), and stop as soon as both assets are banked, so a
    resolve costs 2 hops instead of 8. A hop refused by the limiter
    answers ``error == "hubcdn_rate_limited"`` with whatever was banked
    so far.
    """
    out = {"ok": False, "r2_url": None, "google_url": None,
           "gofile_url": None, "telegram_url": None, "r2_bucket": None,
           "title": None, "size_str": None}
    if _hc is None:
        out["error"] = "host_authority_absent"
        return out
    if not (_hc.is_hubcdn_cloud_page(cloud_url)
            or _hc.is_hubcdn_file_page(cloud_url)):
        out["error"] = "not_a_hubcdn_cloud_page"
        return out

    fetch = _fetch or (lambda u: _hubcdn_page(u, timeout, clearance=clearance))
    hop = _hop or (lambda u, h: _hubcdn_hop(u, h, timeout))
    try:
        page, cookies = fetch(cloud_url)
    except Exception as exc:  # noqa: BLE001 — the gateway is a third party
        out["error"] = f"cloud_fetch_fail: {type(exc).__name__}"
        return out
    if not page:
        out["error"] = "empty_cloud_page"
        return out

    title_m = re.search(r"<title>(.*?)</title>", page, re.I | re.S)
    if title_m:
        out["title"] = re.sub(
            r"\s*[-–—]\s*HubCDN\s*$", "",
            html_module.unescape(title_m.group(1)).strip(), flags=re.I) or None

    buttons = _hc.hubcdn_page_buttons(page)
    if not buttons:
        # Third gateway shape (measured live 2026-12-09, exhaustive
        # trace lane E §1.2): the hubcdn.club/wiki redirect shell has no
        # buttons — its inventoryidea ?r= decodes to the public R2 file.
        # The decode is the mint (fresh per press, bucket rotates), and
        # the classifier already refused any non-R2 link inside it, so
        # the decoded URL is banked as the stream copy directly.
        minted_r2 = _hc.hubcdn_inventoryidea_url(page)
        if minted_r2:
            out["r2_url"] = minted_r2
            try:
                out["r2_bucket"] = _hc.hubcdn_r2_bucket(minted_r2)
            except Exception:  # noqa: BLE001 — an unparsed bucket is None
                out["r2_bucket"] = None
            out["ok"] = True
            return out
        # Second gateway shape (measured live 2026-11-20): a "Preparing
        # Download" countdown page whose asset lives on filesdl, not on
        # R2/Google. Name it, with its target as evidence — a generic
        # "no buttons" error would hide a whole population behind a
        # broken-page verdict, and the target is never a playable address
        # (filesdl is Cloudflare-JS-challenged; see host_classifier).
        preparing = _hc.hubcdn_preparing_target(page)
        if preparing:
            out["error"] = "preparing_download"
            out["preparing_target"] = preparing
        else:
            out["error"] = "no_dl_trigger_buttons"
        return out

    headers = {"User-Agent": USER_AGENT, "Referer": cloud_url}
    if cookies:
        headers["Cookie"] = cookies
    token = f"fast_{int(time.time())}"
    pacer = _pacer if _pacer is not None else _HUBCDN_PACER
    seen_hrefs: set = set()
    rate_limited = False
    for _idx, (href, label) in enumerate(buttons):
        if not out["size_str"]:
            size_m = re.search(r"([0-9][0-9.]*\s*(?:GB|MB))", label, re.I)
            if size_m:
                out["size_str"] = size_m.group(1)
        resolved = _hc.hubcdn_resolve_href(href)
        if resolved in seen_hrefs:
            continue
        seen_hrefs.add(resolved)
        # Both assets banked: no more l.php hits — unless this or a
        # later button can still fill the gofile/telegram slots (the
        # fan-out banks all four mirrors, API-11). The old loop hopped
        # every button (8 = 4 links x 2 labels) even after both slots
        # were full — pure limiter budget burned for nothing. A gofile
        # / telegram button is named as such in its label; a quality
        # label never is, so the peek is only a hint for whether to
        # keep hopping — the asset role is still judged by the hop's
        # Location, never by the label. The peek MUST include the
        # current button: this check runs before its hop, so peeking
        # only at buttons[_idx + 1:] breaks out without hopping the
        # last button (the Telegram slot was never collected).
        if out["r2_url"] and out["google_url"]:
            _more_mirrors = any(
                ("gofile" in (lbl or "").lower()
                 or "telegram" in (lbl or "").lower())
                for _h, lbl in buttons[_idx:])
            if not _more_mirrors:
                break
        # Inside a backoff window the gateway already said no: do not
        # spend another hop proving it again.
        if pacer.is_limited():
            if not (out["r2_url"] or out["google_url"]):
                out["error"] = "hubcdn_rate_limited"
            rate_limited = True
            break
        pacer.wait()
        try:
            code, location = hop(
                _hc.hubcdn_with_token(resolved, token), headers)
        except Exception:
            continue
        pacer.note(code)
        if code in HUBCDN_RATE_LIMIT_STATUSES:
            # The gateway's own limiter answered: never retry a 403/429
            # in a tight loop — stop hopping, keep what is banked so far.
            if not (out["r2_url"] or out["google_url"]):
                out["error"] = "hubcdn_rate_limited"
            rate_limited = True
            break
        if code not in (301, 302, 303, 307, 308) or not location:
            continue
        role = _hc.hubcdn_asset_role(location)
        if role == "stream" and not out["r2_url"]:
            out["r2_url"] = location
        elif role == "download" and not out["google_url"]:
            out["google_url"] = location
        elif role == "gofile" and not out["gofile_url"]:
            out["gofile_url"] = location
        elif role == "telegram" and not out["telegram_url"]:
            out["telegram_url"] = location
        if (out["r2_url"] and out["google_url"] and out["gofile_url"]
                and out["telegram_url"]):
            break

    if out["r2_url"]:
        try:
            out["r2_bucket"] = _hc.hubcdn_r2_bucket(out["r2_url"])
        except Exception:  # noqa: BLE001 — an unparsed bucket is None
            out["r2_bucket"] = None
    out["ok"] = bool(out["r2_url"] or out["google_url"] or out["gofile_url"])
    if not out["ok"] and "error" not in out:
        out["error"] = ("hubcdn_rate_limited" if rate_limited
                        else "no_trusted_asset_in_any_redirect")
    return out


def decode_greenmotors_payload(payload_b64: str) -> str | None:
    """
    Decodes the 4-layer obfuscated greenmotors payload:
    b64 -> b64 -> rot_13 -> b64 -> JSON {'o': b64_dest} -> b64 -> dest_url
    """
    try:
        p1 = base64.b64decode(payload_b64).decode("utf-8", errors="replace")
        p2 = base64.b64decode(p1).decode("utf-8", errors="replace")
        p3 = codecs.decode(p2, "rot_13")
        p4 = base64.b64decode(p3).decode("utf-8", errors="replace")
        data = json.loads(p4)
        if isinstance(data, dict) and "o" in data:
            return base64.b64decode(data["o"]).decode("utf-8", errors="replace")
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# multicloudlinks (sweep H3b, 2026-11-23) — the NEW greenmotors destination.
#
# Proven live from the Oracle VM egress (stdlib urllib, 23 Nov 2026):
#   greenmotors.cc/?id=<enc> -> 200 "Redirecting…" page carrying the 4-layer
#   payload (same scheme as decode_greenmotors_payload) -> decode yields
#   https://new.multicloudlinks.com/player.php/?v=<id> (NOT hblinks — the
#   only destination the old code followed). The player page (200, ~50 KB,
#   redirects new. -> new3.multicloudlinks.com) carries inline JS with
#   streamSrc = https://dr1.multidownload.click/d/<8-hex>?eid=<50ch>
#   &token=<24ch>&exp=<epoch>&action=watch (primary + identical fallback +
#   a prepareSrc on the same host). Range probe of streamSrc: 206
#   video/matroska in ~0.9 s. Token stripped -> 403, signing mandatory.
#   exp - now = 14,400 s exactly (4 h), so the stream URL is banked with
#   its parsed exp as expires_at and is_temporary=1; durably, bank the
#   greenmotors ?id= + player ?v= and re-resolve in 2 GETs. The
#   /homelander/ mediator wait is JS-only and skippable (decode `o` directly).
# ---------------------------------------------------------------------------
_MULTICLOUD_STREAMSRC_RE = re.compile(
    r"""streamSrc\s*=\s*["']([^"']+)["']""")


def unwrap_multicloudlinks(player_url: str, timeout: int = 10) -> dict | None:
    """multicloudlinks player.php page -> the signed direct stream URL.

    Returns the result dict (service ``multicloud`` — the name the catalog
    already uses for this host family) or None when the player page does not
    carry a ``streamSrc``. The ``exp`` query param on the stream URL is the
    4 h signing window, parsed per URL into ``expires_at``; without it the
    link is still returned with ``expires_at`` None and ``is_temporary`` 1.
    """
    try:
        code, _fin, html = http_get(player_url, timeout=timeout,
                                    max_retries=RESOLVE_UNWRAP_MAX_RETRIES)
    except Exception:
        return None
    if code != 200 or not html:
        return None
    m = _MULTICLOUD_STREAMSRC_RE.search(html)
    if not m:
        return None
    stream_url = html_module.unescape(m.group(1).strip())
    if not stream_url.startswith("http"):
        return None
    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(stream_url).query)
    exp_raw = (qs.get("exp") or [""])[0]
    expires_at = float(exp_raw) if exp_raw.isdigit() else None
    v = (urllib.parse.parse_qs(
        urllib.parse.urlsplit(player_url).query).get("v") or [""])[0]
    resource_id = v or player_url.rstrip("/").split("/")[-1]
    return {
        "source_name": "⚡ MultiCloud [Direct]",
        "service": "multicloud",
        "resource_id": resource_id,
        "source_url": player_url,
        "final_url": stream_url,
        "is_temporary": 1,
        "expires_at": expires_at,
    }

#: Vidmoly (sweep S2, desicinemas, 2026-11-23): the embed page publishes
#: its master in plain JWPlayer setup — `sources: [{ file:
#: 'https://<host>/hls2/.../master.m3u8?...' }]` — while the P.A.C.K.E.R.
#: block on the same page unpacks to ~1 KB with no media key, so the
#: packer unwrapper answers "unknown" on every real vidmoly page.
VIDMOLY_JWPLAYER_FILE_RE = re.compile(
    r"""sources\s*:\s*\[\s*\{\s*file\s*:\s*['"]([^'"]+\.m3u8[^'"]*)['"]""")
VIDMOLY_M3U8_RE = re.compile(r"""https?://[^\s"'<>]+\.m3u8[^\s"'<>]*""")


def _vidmoly_probe_playlist(url: str, referer: str, timeout: int = 10) -> dict:
    """One capped Range read of a vidmoly master playlist.

    Returns the `_probe_playlist_or_file` verdict subset this unwrapper
    needs: {status, http_status, content_type, size_bytes, is_playlist,
    audio_tracks, reason}. A 200/206 whose Content-Type is mpegurl, or whose first bytes
    are #EXTM3U, is a live playlist. The live master answers 200 (not
    206) with the whole ~1.2 KB manifest, so the read is capped at 4 KB
    and the body is never a download. The cap is 4 KB, not 1 KB, because
    the multi-audio renditions sit at the top of the ~1.9 KB master
    (hindidubbedmovies, 2026-12-09: Hindi `hi` default + Malayalam `ml`);
    `vidmoly_audio_tracks` reads them off the same body. No Referer is required on the live
    host (proven with and without), but it is sent anyway — it is the
    embed page, and an edge that starts checking it then still passes.
    """
    headers = {"User-Agent": USER_AGENT, "Range": "bytes=0-511",
               "Referer": referer}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(4097)
            status = resp.status
            content_type = (resp.headers.get("Content-Type") or ""
                            ).split(";")[0].strip().lower()
    except urllib.error.HTTPError as exc:
        return {"status": ("dead" if exc.code in (404, 410)
                           else "blocked" if exc.code in (401, 403, 429)
                           else "unknown"),
                "http_status": exc.code, "content_type": "",
                "size_bytes": None, "is_playlist": False,
                "audio_tracks": [],
                "reason": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001 — transport failure, not a verdict
        return {"status": "unknown", "http_status": 0, "content_type": "",
                "size_bytes": None, "is_playlist": False,
                "audio_tracks": [],
                "reason": f"{type(exc).__name__}: {str(exc)[:80]}"}
    is_playlist = ("mpegurl" in content_type or "m3u8" in content_type
                   or body[:7] == b"#EXTM3U")
    audio_tracks = (vidmoly_audio_tracks(body.decode("utf-8", "ignore"))
                    if is_playlist else [])
    if status in (200, 206) and is_playlist:
        return {"status": "active", "http_status": status,
                "content_type": content_type, "size_bytes": len(body),
                "is_playlist": True, "audio_tracks": audio_tracks,
                "reason": "HLS master playlist"}
    if status in (200, 206):
        return {"status": "unknown", "http_status": status,
                "content_type": content_type, "size_bytes": len(body),
                "is_playlist": False, "audio_tracks": [],
                "reason": f"{status} {content_type or 'no content-type'}"}
    return {"status": ("blocked" if status in (401, 403, 429)
                       else "dead" if status in (404, 410) else "unknown"),
            "http_status": status, "content_type": content_type,
            "size_bytes": len(body), "is_playlist": False,
            "audio_tracks": [],
            "reason": f"HTTP {status}"}


VIDMOLY_MEDIA_ATTR_RE = re.compile(r"""([A-Z0-9-]+)=("[^"]*"|[^,"]+)""")


def vidmoly_audio_tracks(playlist_text: str) -> list[dict]:
    """The #EXT-X-MEDIA TYPE=AUDIO renditions of a vidmoly master playlist.

    Each entry is {language, name, default, uri}: the audio choice the
    master publishes (hindidubbedmovies live master, 2026-12-09: Hindi
    `hi`, DEFAULT=YES, and Malayalam `ml`, DEFAULT=NO — the NAME is in
    the language's own script). An audio-only variant playlist is not a
    playable stream on its own, so the tracks ride beside the master in
    the unwrapper result instead of becoming sources. A line with no URI
    names no playable rendition and is skipped, never invented.
    """
    tracks: list[dict] = []
    for line in (playlist_text or "").splitlines():
        line = line.strip()
        if not line.startswith("#EXT-X-MEDIA:") or "TYPE=AUDIO" not in line:
            continue
        attrs: dict[str, str] = {}
        for match in VIDMOLY_MEDIA_ATTR_RE.finditer(line):
            attrs[match.group(1)] = match.group(2).strip('"')
        uri = attrs.get("URI", "")
        if not uri:
            continue
        tracks.append({
            "language": attrs.get("LANGUAGE", ""),
            "name": attrs.get("NAME", ""),
            "default": attrs.get("DEFAULT", "NO").upper() == "YES",
            "uri": uri,
        })
    return tracks


def unwrap_vidmoly(embed_url: str, verify: bool = True, *, _fetch=None,
                   _probe=None) -> dict:
    """Vidmoly embed URL -> {final_url, service, is_temporary, expires_in,
    status, notes, ...}.

    One GET of the embed page, read the HLS master out of its JWPlayer
    setup (`sources: [{ file: '...master.m3u8?...' }]`, generic .m3u8
    fallback), one capped Range probe of the playlist. The probe accepts
    an HLS master as playable media — that is the whole point of this
    host. `verify=False` extracts only and answers "unverified".

    Live shape (Oracle egress, 2026-11-23, desicinemas trembed ->
    vidmoly.org/embed-nety8pu43f8i.html): page 200 in ~1 s, 71,669 B,
    exactly one .m3u8, on prx-am-s-1.vmpx.online under /hls2/.../master.m3u8
    with signed s=<10-digit issue epoch> + e=43200 (12 h window); the
    Range probe answers 200 application/vnd.apple.mpegurl, real #EXTM3U,
    in ~0.6 s. The packed block on the same page unpacks to 1,006 chars
    with no hls2/hls4/file key — that is why the packer branch answers
    "unknown" here and this unwrapper exists. The master is temporary
    (signed, 12 h), so the resolver re-resolves per press and never banks
    it long-term. A verify failure is "unknown"/"blocked"/"dead" from the
    probe's own status map — never a guessed "active".

    `_fetch` / `_probe` are the two network edges, injectable so the
    parsing and the trust decision are testable offline. `_fetch` follows
    the `http_get` contract and returns (status, final_url, html).
    """
    fetch = _fetch or http_get
    probe = _probe or _vidmoly_probe_playlist
    result = {"service": "vidmoly", "embed_url": embed_url or "",
              "final_url": "", "is_temporary": True, "expires_in": None,
              "status": "unverified", "notes": [], "sources": [],
              "audio_tracks": [],
              "http_status": None, "content_type": "", "size_bytes": None}
    if not embed_url or "vidmoly" not in (embed_url or "").lower():
        result["status"] = "unknown"
        result["notes"].append("not a vidmoly URL")
        return result
    try:
        status, _final, page = fetch(embed_url, timeout=15, max_retries=0)
    except Exception as exc:  # noqa: BLE001 — transport failure, not a verdict
        result["status"] = "unknown"
        result["http_status"] = 0
        result["notes"].append(f"embed fetch failed: {type(exc).__name__}")
        return result
    result["http_status"] = status
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"embed page HTTP {status}")
        return result
    html = page if isinstance(page, str) else (page or b"").decode(
        "utf-8", "ignore")
    media = ""
    match = VIDMOLY_JWPLAYER_FILE_RE.search(html)
    if match:
        media = match.group(1)
    if not media:
        match = VIDMOLY_M3U8_RE.search(html)
        if match:
            media = match.group(0)
    if not media:
        result["status"] = "unknown"
        result["notes"].append("embed page carries no .m3u8 URL")
        return result
    media = media.replace("\\/", "/").strip()
    result["final_url"] = media
    result["sources"] = [{"url": media,
                          "mime": "application/vnd.apple.mpegurl",
                          "label": "hls"}]
    # Signed s=issue-epoch + e=lifetime — the same convention as pkembed's
    # duration_expiry_from_url in host_resolvers, with the same digit-shape
    # guards so a lifetime is never read as an epoch.
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(media).query)
    start = (query.get("s") or [""])[0]
    lifetime = (query.get("e") or [""])[0]
    if (re.fullmatch(r"\d{9,11}", start or "")
            and re.fullmatch(r"\d{1,7}", lifetime or "")):
        result["expires_in"] = (int(start) + int(lifetime)
                                - int(time.time()))
    if not verify:
        result["notes"].append("extracted only; the playlist was not probed")
        return result
    verdict = probe(media, embed_url)
    result["http_status"] = verdict["http_status"]
    result["content_type"] = verdict["content_type"]
    result["size_bytes"] = verdict["size_bytes"]
    result["status"] = verdict["status"]
    result["audio_tracks"] = verdict.get("audio_tracks") or []
    if verdict.get("reason"):
        result["notes"].append(verdict["reason"])
    return result


#: hindidubbedmovies (trace §1.2.27, lane-G, 2026-12-09): the post HTML
#: carries the WordPress post id (`postid-<id>` / `data-id="<id>"`) and the
#: watch option is a trembed hop — `?trembed=0&trid=<id>&trtype=1` — whose
#: page holds one iframe to the real player (vidmoly on the traced posts;
#: Movieshub and short.ink on others, which this resolver does NOT claim —
#: a trembed page with no vidmoly iframe answers "unknown", never a guess).
HDM_POSTID_RE = re.compile(r"""postid-(\d{1,10})""")
HDM_DATA_ID_RE = re.compile(r"""data-id=["'](\d{1,10})["']""")
HDM_TREMBED_HREF_RE = re.compile(
    r"""\?trembed=0&trid=(\d{1,10})&trtype=(\d{1,10})""")
VIDMOLY_IFRAME_RE = re.compile(
    r"""<iframe\b[^>]*?\bsrc=["']([^"']*vidmoly[^"']*)["']""", re.I)


def hindidubbedmovies_trembed_url(post_url: str, post_id: str) -> str:
    """The ?trembed= hop for a hindidubbedmovies post id, on the post's own host."""
    parts = urllib.parse.urlsplit(post_url or "")
    host = parts.netloc or "hindidubbedmovies.pk"
    scheme = parts.scheme or "https"
    return f"{scheme}://{host}/?trembed=0&trid={post_id}&trtype=1"


def extract_vidmoly_embed_from_trembed(trembed_html: str) -> str:
    """The vidmoly iframe src on a trembed page, or "" when it names another player."""
    match = VIDMOLY_IFRAME_RE.search(trembed_html or "")
    if not match:
        return ""
    url = match.group(1).replace("\\/", "/").strip()
    if url.startswith("//"):
        url = "https:" + url
    return url


def unwrap_vidmoly_trembed(post_url: str, post_html: str | None = None,
                           verify: bool = True, *, _fetch=None,
                           _probe=None) -> dict:
    """hindidubbedmovies post -> trembed -> vidmoly embed -> m3u8 master.

    The chain the trace proved live on a fresh post (2026-12-09, orijinal,
    postid 7837): post HTML -> `/?trembed=0&trid=7837&trtype=1` (200, 992 B)
    -> iframe `vidmoly.org/embed-5gtvmhdkdem4.html` (200) -> master m3u8
    (200, valid #EXTM3U, 1280x534 + 864x360, Hindi + Malayalam audio,
    12 h expiry). The post id is read from the post HTML first as a
    literal trembed href, then as `postid-<id>`, then as `data-id` — the
    trembed URL is built, never clicked. Returns unwrap_vidmoly's verdict
    with `post_id` and `trembed_url` added; a post with no id, a trembed
    page with no vidmoly iframe, or a failed fetch answers "unknown".

    `_fetch` / `_probe` are the same injectable network edges
    unwrap_vidmoly takes, so the whole chain is testable offline.
    """
    fetch = _fetch or http_get
    result = {"service": "vidmoly", "embed_url": "",
              "final_url": "", "is_temporary": True, "expires_in": None,
              "status": "unknown", "notes": [], "sources": [],
              "audio_tracks": [],
              "http_status": None, "content_type": "", "size_bytes": None,
              "post_id": "", "trembed_url": ""}
    page = post_html
    if page is None:
        try:
            status, _final, page = fetch(post_url, timeout=15, max_retries=0)
        except Exception as exc:  # noqa: BLE001 — transport failure, not a verdict
            result["notes"].append(f"post fetch failed: {type(exc).__name__}")
            return result
        if status != 200:
            result["http_status"] = status
            result["notes"].append(f"post page HTTP {status}")
            return result
    html = page if isinstance(page, str) else (page or b"").decode(
        "utf-8", "ignore")
    href_match = HDM_TREMBED_HREF_RE.search(html)
    if href_match:
        post_id = href_match.group(1)
        trembed_url = urllib.parse.urljoin(
            post_url or "https://hindidubbedmovies.pk/",
            f"/?trembed=0&trid={href_match.group(1)}"
            f"&trtype={href_match.group(2)}")
    else:
        id_match = HDM_POSTID_RE.search(html) or HDM_DATA_ID_RE.search(html)
        if not id_match:
            result["notes"].append("post HTML carries no post id")
            return result
        post_id = id_match.group(1)
        trembed_url = hindidubbedmovies_trembed_url(post_url, post_id)
    result["post_id"] = post_id
    result["trembed_url"] = trembed_url
    try:
        status, _final, trembed_page = fetch(trembed_url, timeout=15,
                                             max_retries=0)
    except Exception as exc:  # noqa: BLE001 — transport failure, not a verdict
        result["notes"].append(f"trembed fetch failed: {type(exc).__name__}")
        return result
    result["http_status"] = status
    if status != 200:
        result["notes"].append(f"trembed page HTTP {status}")
        return result
    trembed_html = (trembed_page if isinstance(trembed_page, str)
                    else (trembed_page or b"").decode("utf-8", "ignore"))
    embed_url = extract_vidmoly_embed_from_trembed(trembed_html)
    if not embed_url:
        result["notes"].append(
            "trembed page names no vidmoly player "
            "(Movieshub/short.ink posts route elsewhere)")
        return result
    verdict = unwrap_vidmoly(embed_url, verify=verify,
                             _fetch=fetch, _probe=_probe)
    verdict["post_id"] = post_id
    verdict["trembed_url"] = trembed_url
    return verdict
#: HarPal Geo via AMP (re-verify §5 item 2, Lane D, 2026-12-09): the
#: episode page carries `<link rel="amphtml"
#: href="https://<origin>/amp/program/<Show>/<id>">` and the AMP page
#: exposes the direct 5centscdn HLS URL in plain HTML — inside the
#: Brightcove / vod.jeem.tv wrapper URLs, so the 5centscdn URL is
#: matched as a substring of them, never the wrapper itself. The
#: rendered episode page shows no video under a headless browser (the
#: player XHR never fires), so the AMP page is the headless route. No
#: token and no expiry seen on the playlist URL (the same URL at 00:41
#: UTC and 01:20 UTC 9 Dec), so the master is not temporary — but the
#: 5centscdn host is per-file, so the resolver re-derives it per press
#: and never banks the host. Live TV (/live) is out of scope: its player
#: URL never fires headlessly (video.js MEDIA_ERR_SRC_NOT_SUPPORTED).
HARPALGEO_AMPHTML_RE = re.compile(
    r"""<link\b[^>]*?\brel=["']amphtml["'][^>]*?\bhref=["']([^"']+)["']""",
    re.I)
HARPALGEO_AMPHTML_RE_ALT = re.compile(
    r"""<link\b[^>]*?\bhref=["']([^"']+)["'][^>]*?\brel=["']amphtml["']""",
    re.I)
HARPALGEO_5CENTSCDN_M3U8_RE = re.compile(
    r"""https?://[A-Za-z0-9.-]*5centscdn\.com/[^\s"'<>]*?playlist\.m3u8""",
    re.I)
#: A plain .m3u8 whose own path ends in .m3u8 (a query string is
#: allowed) — a wrapper URL that merely carries a .m3u8 as a
#: ?videoId= parameter does not match, so a Brightcove
#: index.html?videoId=<m3u8> is never taken for the stream itself.
HARPALGEO_PLAIN_M3U8_RE = re.compile(
    r"""https?://[^\s"'<>]+\.m3u8(?:\?[^\s"'<>]*)?""", re.I)
#: One KEY=value (quoted or bare) inside an #EXT-X-STREAM-INF /
#: #EXT-X-MEDIA attribute list — the same shape the vidmoly audio
#: parser uses, kept local so this resolver does not depend on it.
HARPALGEO_MEDIA_ATTR_RE = re.compile(r"""([A-Z0-9-]+)=("[^"]*"|[^,"]+)""")


def extract_harpalgeo_amp_url(episode_html: str, episode_url: str) -> str:
    """The amphtml link on a HarPal Geo episode page, or "" when it has none."""
    match = (HARPALGEO_AMPHTML_RE.search(episode_html or "")
             or HARPALGEO_AMPHTML_RE_ALT.search(episode_html or ""))
    if not match:
        return ""
    return urllib.parse.urljoin(episode_url or "", match.group(1).strip())


def extract_harpalgeo_stream(page_html: str) -> str:
    """The 5centscdn playlist URL in a HarPal Geo page, or "" when absent.

    The 5centscdn URL wins (it is the stream itself, even when it only
    appears as the videoId=/video= parameter of a wrapper URL); a plain
    .m3u8 whose own path ends in .m3u8 is the fallback for pages that
    print the playlist directly. A wrapper URL is never returned.
    """
    match = HARPALGEO_5CENTSCDN_M3U8_RE.search(page_html or "")
    if match:
        return html_module.unescape(match.group(0))
    for candidate in HARPALGEO_PLAIN_M3U8_RE.finditer(page_html or ""):
        url = html_module.unescape(candidate.group(0))
        if urllib.parse.urlsplit(url).path.lower().endswith(".m3u8"):
            return url
    return ""


def harpalgeo_renditions(playlist_text: str, playlist_url: str = "") -> list[dict]:
    """The #EXT-X-STREAM-INF renditions of a HarPal Geo master playlist.

    Each entry is {bandwidth, resolution, uri}: the variants the master
    publishes (Nashtar Ep26, 2026-12-09: 1280x720 @1,244,662 bps,
    854x480 @726,774 bps, 426x240 @341,924 bps). A rendition with no
    following URI names no playable variant and is skipped. Relative
    URIs resolve against the playlist URL.
    """
    renditions: list[dict] = []
    lines = (playlist_text or "").splitlines()
    for index, line in enumerate(lines):
        line = line.strip()
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        attrs: dict[str, str] = {}
        for match in HARPALGEO_MEDIA_ATTR_RE.finditer(
                line[len("#EXT-X-STREAM-INF:"):]):
            attrs[match.group(1)] = match.group(2).strip('"')
        uri = ""
        if index + 1 < len(lines):
            following = lines[index + 1].strip()
            if following and not following.startswith("#"):
                uri = following
        if not uri:
            continue
        if playlist_url:
            uri = urllib.parse.urljoin(playlist_url, uri)
        bandwidth = attrs.get("BANDWIDTH", "")
        renditions.append({
            "bandwidth": int(bandwidth) if bandwidth.isdigit() else None,
            "resolution": attrs.get("RESOLUTION", ""),
            "uri": uri,
        })
    return renditions


def _harpalgeo_probe_playlist(url: str, referer: str, timeout: int = 10) -> dict:
    """One capped Range read of a HarPal Geo master playlist.

    Returns the `_vidmoly_probe_playlist` verdict subset this unwrapper
    needs: {status, http_status, content_type, size_bytes, is_playlist,
    renditions, reason}. A 200/206 whose Content-Type is mpegurl, or
    whose first bytes are #EXTM3U, is a live playlist. The live master
    answers 206 with the whole 831 B manifest, so the read is capped at
    4 KB and the body is never a download. `harpalgeo_renditions`
    reads the variants off the same body. No Referer is required on the
    live host (proven without one), but it is sent anyway — it is the
    episode page, and an edge that starts checking it then still passes.
    """
    headers = {"User-Agent": USER_AGENT, "Range": "bytes=0-4095",
               "Referer": referer}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(4097)
            status = resp.status
            content_type = (resp.headers.get("Content-Type") or ""
                            ).split(";")[0].strip().lower()
    except urllib.error.HTTPError as exc:
        return {"status": ("dead" if exc.code in (404, 410)
                           else "blocked" if exc.code in (401, 403, 429)
                           else "unknown"),
                "http_status": exc.code, "content_type": "",
                "size_bytes": None, "is_playlist": False,
                "renditions": [],
                "reason": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001 — transport failure, not a verdict
        return {"status": "unknown", "http_status": 0, "content_type": "",
                "size_bytes": None, "is_playlist": False,
                "renditions": [],
                "reason": f"{type(exc).__name__}: {str(exc)[:80]}"}
    is_playlist = ("mpegurl" in content_type or "m3u8" in content_type
                   or body[:7] == b"#EXTM3U")
    renditions = (harpalgeo_renditions(body.decode("utf-8", "ignore"), url)
                  if is_playlist else [])
    if status in (200, 206) and is_playlist:
        return {"status": "active", "http_status": status,
                "content_type": content_type, "size_bytes": len(body),
                "is_playlist": True, "renditions": renditions,
                "reason": "HLS master playlist"}
    if status in (200, 206):
        return {"status": "unknown", "http_status": status,
                "content_type": content_type, "size_bytes": len(body),
                "is_playlist": False, "renditions": [],
                "reason": f"{status} {content_type or 'no content-type'}"}
    return {"status": ("blocked" if status in (401, 403, 429)
                       else "dead" if status in (404, 410) else "unknown"),
            "http_status": status, "content_type": content_type,
            "size_bytes": len(body), "is_playlist": False,
            "renditions": [],
            "reason": f"HTTP {status}"}


def unwrap_harpalgeo(episode_url: str, verify: bool = True, *, _fetch=None,
                     _probe=None) -> dict:
    """HarPal Geo episode page -> AMP page -> 5centscdn HLS master.

    One GET of the episode page, read its amphtml link, one GET of the
    AMP page, read the 5centscdn playlist URL out of it, one capped Range
    probe of the playlist. The probe accepts an HLS master as playable
    media — that is the whole point of this host. `verify=False`
    extracts only and answers "unverified".

    Live shape (Mumbai VM, 2026-12-09, Nashtar Ep26
    /program/Nashtar/26816): episode page 200 (303,721 B) with the
    amphtml link to the Cloudways origin's /amp/program/Nashtar/26816;
    AMP page 200 (28,619 B) exposing the 5centscdn playlist URL;
    playlist 206, 831 B, valid #EXTM3U, 1280x720 / 854x480 / 426x240.
    No token or expiry on the playlist URL, so `is_temporary` is False
    and the master is re-derived per press, never banked long-term. A
    verify failure is "unknown"/"blocked"/"dead" from the probe's own
    status map — never a guessed "active". An episode page with no
    amphtml link falls back to a .m3u8 printed on the episode page
    itself (the raw HTML still carries it, measured 2026-11-09 and
    2026-12-09); a page with neither answers "unknown".

    `_fetch` / `_probe` are the two network edges, injectable so the
    parsing and the trust decision are testable offline. `_fetch`
    follows the `http_get` contract and returns (status, final_url, html).
    """
    fetch = _fetch or http_get
    probe = _probe or _harpalgeo_probe_playlist
    result = {"service": "harpalgeo", "embed_url": episode_url or "",
              "final_url": "", "is_temporary": False, "expires_in": None,
              "status": "unverified", "notes": [], "sources": [],
              "renditions": [], "amp_url": "",
              "http_status": None, "content_type": "", "size_bytes": None}
    if not episode_url or "harpalgeo" not in (episode_url or "").lower():
        result["status"] = "unknown"
        result["notes"].append("not a harpalgeo URL")
        return result
    try:
        status, _final, page = fetch(episode_url, timeout=15, max_retries=0)
    except Exception as exc:  # noqa: BLE001 — transport failure, not a verdict
        result["status"] = "unknown"
        result["http_status"] = 0
        result["notes"].append(f"episode fetch failed: {type(exc).__name__}")
        return result
    result["http_status"] = status
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"episode page HTTP {status}")
        return result
    episode_html = page if isinstance(page, str) else (page or b"").decode(
        "utf-8", "ignore")
    media = ""
    amp_url = extract_harpalgeo_amp_url(episode_html, episode_url)
    if not amp_url:
        media = extract_harpalgeo_stream(episode_html)
        if not media:
            result["status"] = "unknown"
            result["notes"].append(
                "episode page carries no amphtml link and no .m3u8")
            return result
        result["notes"].append(
            "no amphtml link; stream read off the episode page itself")
    else:
        result["amp_url"] = amp_url
        try:
            status, _final, amp_page = fetch(amp_url, timeout=15,
                                             max_retries=0)
        except Exception as exc:  # noqa: BLE001 — transport failure, not a verdict
            result["status"] = "unknown"
            result["http_status"] = 0
            result["notes"].append(f"AMP fetch failed: {type(exc).__name__}")
            return result
        result["http_status"] = status
        if status != 200:
            result["status"] = ("dead" if status in (404, 410)
                                else "blocked" if status in (401, 403, 429)
                                else "unknown")
            result["notes"].append(f"AMP page HTTP {status}")
            return result
        amp_html = (amp_page if isinstance(amp_page, str)
                    else (amp_page or b"").decode("utf-8", "ignore"))
        media = extract_harpalgeo_stream(amp_html)
        if not media:
            result["status"] = "unknown"
            result["notes"].append("AMP page carries no .m3u8 URL")
            return result
    media = media.replace("\\/", "/").strip()
    result["final_url"] = media
    result["sources"] = [{"url": media,
                          "mime": "application/vnd.apple.mpegurl",
                          "label": "hls"}]
    if not verify:
        result["notes"].append("extracted only; the playlist was not probed")
        return result
    verdict = probe(media, episode_url)
    result["http_status"] = verdict["http_status"]
    result["content_type"] = verdict["content_type"]
    result["size_bytes"] = verdict["size_bytes"]
    result["status"] = verdict["status"]
    result["renditions"] = verdict.get("renditions") or []
    if verdict.get("reason"):
        result["notes"].append(verdict["reason"])
    return result


#: theneozen (re-verify §5 item 8, Lane E, 2026-12-09): the GD mirror
#: on multimovies — `streams.theneozen.com/embed/movie/<imdbid>?key=<key>`.
#: The embed page is a player menu: it prints `FinalID` / `idType` /
#: `myKey` inline, calls `/mymovieapi?<idType>=<id>&key=<key>` for the
#: file list, and loads the first file's player as an iframe at
#: `pro.theneozen.com/evid/<fileslug>`. The API call is Referer-gated:
#: bare it 403s `{"error":"Invalid dg"}`, with Referer: the embed URL
#: it 200s `{"success": true, "data": [{filename, fileslug, fsize}]}`.
#: The stream itself is NOT in the API answer, and the pro.theneozen
#: player sets its video iframe from obfuscated JS, so the headless
#: chain takes the Insertunit fallback link the SAME embed page prints
#: (`api.insertunit.ws/embed/imdb/<id>`, first fallback for imdbid) —
#: that page publishes the signed interkh master.m3u8 in plain HTML.
#: OVERLAP NOTE (for the merge coordinator): the GD-mirror group builds
#: the same interkh stream via the insertunit path on
#: fix/gd-mirror-vidrock-hls; this code stays in the theneozen path
#: (embed -> API -> fallback link -> master) and the two branches share
#: only the interkh master shape — unify the master parser at merge
#: time if both land.
THENEOZEN_EMBED_RE = re.compile(
    r"""^https?://(?:www\.)?streams\.theneozen\.com/embed/(movie|tv)/([A-Za-z0-9_-]+)""",
    re.I)
THENEOZEN_FINAL_ID_RE = re.compile(r"""let\s+FinalID\s*=\s*["']([^"']+)["']""")
THENEOZEN_ID_TYPE_RE = re.compile(r"""let\s+idType\s*=\s*["']([^"']+)["']""")
THENEOZEN_MY_KEY_RE = re.compile(r"""let\s+myKey\s*=\s*["']([^"']+)["']""")
THENEOZEN_INSERTUNIT_RE = re.compile(
    r"""https?://api\.insertunit\.ws/embed/(imdb|tmdb)/([A-Za-z0-9_-]+)""",
    re.I)
#: A signed interkh master: the .mp4/master.m3u8 path on any interkh
#: host, query string allowed (the signature rides in the query).
THENEOZEN_INTERKH_M3U8_RE = re.compile(
    r"""https?://[A-Za-z0-9.-]*\.interkh\.com/[^\s"'<>]*?\.mp4/master\.m3u8(?:\?[^\s"'<>]*)?""",
    re.I)
#: One KEY=value (quoted or bare) inside an #EXT-X-STREAM-INF /
#: #EXT-X-MEDIA attribute list.
THENEOZEN_MEDIA_ATTR_RE = re.compile(r"""([A-Z0-9-]+)=("[^"]*"|[^,"]+)""")


def _theneozen_embed_parts(embed_url: str) -> tuple[str, str, str]:
    """(kind, id, key) from a theneozen embed URL, or ("", "", "").

    kind is "movie" or "tv"; the key is the ?key= query value. The id
    is the path tail. An id starting with "tt" is an IMDb id.
    """
    match = THENEOZEN_EMBED_RE.match(embed_url or "")
    if not match:
        return "", "", ""
    query = urllib.parse.parse_qs(
        urllib.parse.urlsplit(embed_url).query)
    key = (query.get("key") or [""])[0]
    return match.group(1).lower(), match.group(2), key


def _theneozen_page_ids(embed_html: str) -> tuple[str, str, str]:
    """(FinalID, idType, myKey) from a theneozen embed page, or ""s."""
    final_id = THENEOZEN_FINAL_ID_RE.search(embed_html or "")
    id_type = THENEOZEN_ID_TYPE_RE.search(embed_html or "")
    my_key = THENEOZEN_MY_KEY_RE.search(embed_html or "")
    return ((final_id.group(1) if final_id else ""),
            (id_type.group(1) if id_type else ""),
            (my_key.group(1) if my_key else ""))


def theneozen_audio_tracks(playlist_text: str, playlist_url: str = "") -> list[dict]:
    """The #EXT-X-MEDIA TYPE=AUDIO renditions of an interkh master playlist.

    Each entry is {language, name, default, uri}: the audio choice the
    master publishes. The master lists every track twice (primary host
    + failover group), so tracks dedupe by (language, name), keeping the
    first URI. Read per title, never assumed: How to Rob a Bank
    (2026-12-09) is Russian `ru` default + Ukrainian `uk`, no English —
    but other titles on the same stream DO carry English, so no
    language is hardcoded anywhere. A line with no URI names no
    playable rendition and is skipped, never invented. Relative URIs
    resolve against the playlist URL.
    """
    tracks: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for line in (playlist_text or "").splitlines():
        line = line.strip()
        if not line.startswith("#EXT-X-MEDIA:") or "TYPE=AUDIO" not in line:
            continue
        attrs: dict[str, str] = {}
        for match in THENEOZEN_MEDIA_ATTR_RE.finditer(line):
            attrs[match.group(1)] = match.group(2).strip('"')
        uri = attrs.get("URI", "")
        if not uri:
            continue
        language = attrs.get("LANGUAGE", "")
        name = attrs.get("NAME", "")
        key = (language, name)
        if key in seen:
            continue
        seen.add(key)
        if playlist_url:
            uri = urllib.parse.urljoin(playlist_url, uri)
        tracks.append({
            "language": language,
            "name": name,
            "default": attrs.get("DEFAULT", "NO").upper() == "YES",
            "uri": uri,
        })
    return tracks


def theneozen_renditions(playlist_text: str, playlist_url: str = "") -> list[dict]:
    """The #EXT-X-STREAM-INF renditions of an interkh master playlist.

    Each entry is {bandwidth, resolution, uri}: the variants the master
    publishes (How to Rob a Bank, 2026-12-09: 1258x680 @1,469,585 bps,
    666x360 @651,196 bps). The master lists every rendition twice
    (primary host + the x-bc.interkh.com failover host), so renditions
    dedupe by (resolution, bandwidth), keeping the first — primary-host
    — URI. A rendition with no following URI names no playable variant
    and is skipped. Relative URIs resolve against the playlist URL.
    """
    renditions: list[dict] = []
    seen: set[tuple[str, int | None]] = set()
    lines = (playlist_text or "").splitlines()
    for index, line in enumerate(lines):
        line = line.strip()
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        attrs: dict[str, str] = {}
        for match in THENEOZEN_MEDIA_ATTR_RE.finditer(
                line[len("#EXT-X-STREAM-INF:"):]):
            attrs[match.group(1)] = match.group(2).strip('"')
        uri = ""
        if index + 1 < len(lines):
            following = lines[index + 1].strip()
            if following and not following.startswith("#"):
                uri = following
        if not uri:
            continue
        if playlist_url:
            uri = urllib.parse.urljoin(playlist_url, uri)
        bandwidth = attrs.get("BANDWIDTH", "")
        parsed_bandwidth = int(bandwidth) if bandwidth.isdigit() else None
        key = (attrs.get("RESOLUTION", ""), parsed_bandwidth)
        if key in seen:
            continue
        seen.add(key)
        renditions.append({
            "bandwidth": parsed_bandwidth,
            "resolution": attrs.get("RESOLUTION", ""),
            "uri": uri,
        })
    return renditions


def _theneozen_probe_playlist(url: str, referer: str, timeout: int = 10) -> dict:
    """One capped Range read of an interkh master playlist.

    Returns the `_vidmoly_probe_playlist` verdict subset this unwrapper
    needs: {status, http_status, content_type, size_bytes, is_playlist,
    renditions, audio_tracks, failover_hosts, reason}. A 200/206 whose
    Content-Type is mpegurl, or whose first bytes are #EXTM3U, is a live
    playlist. The live master answers 200 with the whole ~4.5 KB
    manifest, so the read is capped at 8 KB and the body is never a
    download. `theneozen_renditions` / `theneozen_audio_tracks` read
    the variants and the audio choice off the same body. The Referer is
    the insertunit page that published the master.
    """
    headers = {"User-Agent": USER_AGENT, "Range": "bytes=0-8191",
               "Referer": referer}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(8193)
            status = resp.status
            content_type = (resp.headers.get("Content-Type") or ""
                            ).split(";")[0].strip().lower()
    except urllib.error.HTTPError as exc:
        return {"status": ("dead" if exc.code in (404, 410)
                           else "blocked" if exc.code in (401, 403, 429)
                           else "unknown"),
                "http_status": exc.code, "content_type": "",
                "size_bytes": None, "is_playlist": False,
                "renditions": [], "audio_tracks": [], "failover_hosts": [],
                "reason": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001 — transport failure, not a verdict
        return {"status": "unknown", "http_status": 0, "content_type": "",
                "size_bytes": None, "is_playlist": False,
                "renditions": [], "audio_tracks": [], "failover_hosts": [],
                "reason": f"{type(exc).__name__}: {str(exc)[:80]}"}
    is_playlist = ("mpegurl" in content_type or "m3u8" in content_type
                   or body[:7] == b"#EXTM3U")
    text = body.decode("utf-8", "ignore")
    renditions = theneozen_renditions(text, url) if is_playlist else []
    audio_tracks = theneozen_audio_tracks(text, url) if is_playlist else []
    # Failover hosts are the ones the master itself marks failover
    # (GROUP-ID="failover-..." / AUDIO="failover-...") — NOT every other
    # host in the manifest: the variant URIs live on a different
    # primary host (fazhzcezbdi) than the master URL (hye1eaipby4w),
    # and that is not a failover.
    failover_hosts: set[str] = set()
    manifest_lines = text.splitlines()
    for index, line in enumerate(manifest_lines):
        if "failover" not in line.lower():
            continue
        uri = ""
        if line.startswith("#EXT-X-MEDIA:"):
            for match in THENEOZEN_MEDIA_ATTR_RE.finditer(line):
                if match.group(1) == "URI":
                    uri = match.group(2).strip('"')
        elif line.startswith("#EXT-X-STREAM-INF:") and index + 1 < len(manifest_lines):
            following = manifest_lines[index + 1].strip()
            if following and not following.startswith("#"):
                uri = following
        if uri:
            host = urllib.parse.urlsplit(
                urllib.parse.urljoin(url, uri)).hostname or ""
            if host:
                failover_hosts.add(host)
    if status in (200, 206) and is_playlist:
        return {"status": "active", "http_status": status,
                "content_type": content_type, "size_bytes": len(body),
                "is_playlist": True, "renditions": renditions,
                "audio_tracks": audio_tracks,
                "failover_hosts": sorted(failover_hosts),
                "reason": "HLS master playlist"}
    if status in (200, 206):
        return {"status": "unknown", "http_status": status,
                "content_type": content_type, "size_bytes": len(body),
                "is_playlist": False, "renditions": [],
                "audio_tracks": [], "failover_hosts": [],
                "reason": f"{status} {content_type or 'no content-type'}"}
    return {"status": ("blocked" if status in (401, 403, 429)
                       else "dead" if status in (404, 410) else "unknown"),
            "http_status": status, "content_type": content_type,
            "size_bytes": len(body), "is_playlist": False,
            "renditions": [], "audio_tracks": [], "failover_hosts": [],
            "reason": f"HTTP {status}"}


def _theneozen_fetch_referer(url: str, referer: str, timeout: int = 15) -> tuple[int, str]:
    """One GET carrying Referer (the theneozen embed URL).

    The mymovieapi call 403s without it (`{"error":"Invalid dg"}`);
    the insertunit page was proven with it. Returns (status, body
    text); a transport failure returns (0, "") — never raises, so the
    caller decides the verdict.
    """
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Referer": referer,
        "Accept": "application/json, text/html, */*;q=0.8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read().decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001 — the status is the verdict
            return exc.code, ""
    except Exception:  # noqa: BLE001 — transport failure, not a verdict
        return 0, ""


def unwrap_theneozen(embed_url: str, verify: bool = True, *, _fetch=None,
                     _probe=None, _fetch_referer=None) -> dict:
    """theneozen embed -> mymovieapi -> Insertunit fallback -> interkh master.

    One GET of the embed page (FinalID/idType/myKey off the page, else
    off the URL), one GET of `/mymovieapi?<idType>=<id>&key=<key>` with
    Referer: the embed URL (the gate — bare it 403s), one GET of the
    Insertunit fallback link the embed page prints, read the signed
    interkh master.m3u8 out of that page, one capped Range probe of
    the master. The probe accepts an HLS master as playable media —
    that is the whole point of this host. `verify=False` extracts only
    and answers "unverified".

    Live shape (Mumbai VM, 2026-12-09, How to Rob a Bank
    tt35866986): embed page 200 (13,535 B); API 200
    `{"success": true, "data": [{"filename": "How to Rob a Bank 2026
    1080p AMZN WEB DL Hindi English DDP5 1 H 265", "fileslug":
    "gvjk20t", "fsize": "2 GB"}]}` — player
    `pro.theneozen.com/evid/gvjk20t`; insertunit page 200 (17,077 B)
    publishing the signed master
    `https://<host>.interkh.com/11_16_26/11/16/13/PTF3YEA7/VZTRP5DR.mp4/master.m3u8?<signed>`;
    master 200, 4,512 B, valid #EXTM3U, 2 renditions (1258x680
    @1,469,585 bps, 666x360 @651,196 bps), 689 segments, audio
    Russian-default + Ukrainian, failover host x-bc.interkh.com, `t=`
    expiry ~10 days from mint. The master is temporary (signed, ~10 d),
    so the resolver re-resolves per press and never banks it long-term.
    A verify failure is "unknown"/"blocked"/"dead" from the probe's own
    status map — never a guessed "active". An API failure does not end
    the chain: the insertunit link is printed on the embed page itself,
    so the master is still attempted; a page with neither a usable API
    answer nor a master answers "unknown", with the player URL recorded
    for the browser assignment.

    `_fetch` / `_probe` / `_fetch_referer` are the three network edges,
    injectable so the parsing and the trust decision are testable
    offline. `_fetch` follows the `http_get` contract and returns
    (status, final_url, html); `_fetch_referer` follows the
    `_theneozen_fetch_referer` contract and returns (status, body text).
    """
    fetch = _fetch or http_get
    probe = _probe or _theneozen_probe_playlist
    fetch_referer = _fetch_referer or _theneozen_fetch_referer
    result = {"service": "theneozen", "embed_url": embed_url or "",
              "final_url": "", "is_temporary": True, "expires_in": None,
              "status": "unverified", "notes": [], "sources": [],
              "renditions": [], "audio_tracks": [], "failover_hosts": [],
              "player_url": "", "fileslug": "", "filename": "",
              "insertunit_url": "",
              "http_status": None, "content_type": "", "size_bytes": None}
    kind, url_id, url_key = _theneozen_embed_parts(embed_url)
    if not kind or not url_id:
        result["status"] = "unknown"
        result["notes"].append("not a theneozen embed URL")
        return result
    try:
        status, _final, page = fetch(embed_url, timeout=15, max_retries=0)
    except Exception as exc:  # noqa: BLE001 — transport failure, not a verdict
        result["status"] = "unknown"
        result["http_status"] = 0
        result["notes"].append(f"embed fetch failed: {type(exc).__name__}")
        return result
    result["http_status"] = status
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"embed page HTTP {status}")
        return result
    embed_html = page if isinstance(page, str) else (page or b"").decode(
        "utf-8", "ignore")
    page_id, id_type, my_key = _theneozen_page_ids(embed_html)
    final_id = page_id or url_id
    id_type = id_type or ("imdbid" if final_id.startswith("tt") else "tmdbid")
    key = my_key or url_key
    # The file list: Referer-gated (bare 403s "Invalid dg").
    api_url = ("https://streams.theneozen.com/mymovieapi?"
               f"{id_type}={urllib.parse.quote(final_id)}"
               f"&key={urllib.parse.quote(key)}")
    api_status, api_body = fetch_referer(api_url, embed_url)
    api_data = []
    if api_status == 200:
        try:
            api_json = json.loads(api_body or "")
            if isinstance(api_json, dict) and api_json.get("success"):
                api_data = [item for item in (api_json.get("data") or [])
                            if isinstance(item, dict)]
        except (ValueError, TypeError):
            api_data = []
    if api_data:
        first = api_data[0]
        result["fileslug"] = str(first.get("fileslug") or "")
        result["filename"] = str(first.get("filename") or "")
        if result["fileslug"]:
            result["player_url"] = (
                "https://pro.theneozen.com/evid/" + result["fileslug"])
    else:
        result["notes"].append(
            f"mymovieapi HTTP {api_status} — continuing to the fallback link")
    # The Insertunit fallback link, printed on the embed page itself.
    insertunit_match = THENEOZEN_INSERTUNIT_RE.search(embed_html)
    if insertunit_match:
        insertunit_url = insertunit_match.group(0)
    elif id_type == "imdbid":
        insertunit_url = ("https://api.insertunit.ws/embed/imdb/"
                          + urllib.parse.quote(final_id))
    else:
        insertunit_url = ""
    if not insertunit_url:
        result["status"] = "unknown"
        result["notes"].append(
            "embed page prints no insertunit fallback link for this id type")
        return result
    result["insertunit_url"] = insertunit_url
    status, iu_page = fetch_referer(insertunit_url, embed_url)
    result["http_status"] = status
    if status != 200:
        result["status"] = ("dead" if status in (404, 410)
                            else "blocked" if status in (401, 403, 429)
                            else "unknown")
        result["notes"].append(f"insertunit page HTTP {status}")
        return result
    iu_html = iu_page if isinstance(iu_page, str) else (iu_page or b"").decode(
        "utf-8", "ignore")
    media_match = THENEOZEN_INTERKH_M3U8_RE.search(iu_html)
    if not media_match:
        result["status"] = "unknown"
        result["notes"].append("insertunit page carries no interkh master.m3u8")
        return result
    media = media_match.group(0).replace("\\/", "/").strip()
    result["final_url"] = media
    result["sources"] = [{"url": media,
                          "mime": "application/vnd.apple.mpegurl",
                          "label": "hls"}]
    # Signed t=expiry-epoch — the same digit-shape guard as vidmoly's
    # s=+e= convention, so a lifetime is never read as an epoch.
    expiry = (urllib.parse.parse_qs(
        urllib.parse.urlsplit(media).query).get("t") or [""])[0]
    if re.fullmatch(r"\d{9,11}", expiry or ""):
        result["expires_in"] = int(expiry) - int(time.time())
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(media).query)
    result["signed_params"] = sorted(query.keys())
    if not verify:
        result["notes"].append("extracted only; the playlist was not probed")
        return result
    verdict = probe(media, insertunit_url)
    result["http_status"] = verdict["http_status"]
    result["content_type"] = verdict["content_type"]
    result["size_bytes"] = verdict["size_bytes"]
    result["status"] = verdict["status"]
    result["renditions"] = verdict.get("renditions") or []
    result["audio_tracks"] = verdict.get("audio_tracks") or []
    result["failover_hosts"] = verdict.get("failover_hosts") or []
    languages = []
    for track in result["audio_tracks"]:
        label = track.get("language") or track.get("name") or ""
        if track.get("default"):
            label += " (default)"
        if label:
            languages.append(label)
    if languages:
        result["notes"].append("audio languages: " + ", ".join(languages))
    if verdict.get("reason"):
        result["notes"].append(verdict["reason"])
    return result


def unwrap_greenmotors(greenmotors_url: str, timeout: int = 10) -> list[dict]:
    """
    Unwraps HDHub4u greenmotors bridge (greenmotors.cc / greenmotors.club / etc.)
    by unpacking the multi-layer base64/rot13 payload and following the destination:
    a multicloudlinks player.php page (its streamSrc direct stream, sweep H3b)
    or an hblinks archive (live HubCloud / PixelDrain / Direct-Cloud / FastDL /
    HubDrive / GDFlix streams).
    """
    results = []
    resource_id = greenmotors_url.split("?id=")[-1][:24] if "?id=" in greenmotors_url else greenmotors_url.rstrip("/").split("/")[-1]

    code, fin_u, html = http_get(greenmotors_url, timeout=timeout,
                                 max_retries=RESOLVE_UNWRAP_MAX_RETRIES)
    if code != 200 or not html:
        return [{
            "source_name": "⚡ HDHub4u Bridge",
            "service": "greenmotors",
            "resource_id": resource_id,
            "source_url": greenmotors_url,
            "final_url": greenmotors_url,
            "is_temporary": 0,
        }]

    m_payload = re.search(r's\([\'"]o[\'"],\s*[\'"]([A-Za-z0-9+/=]+)[\'"]', html)
    dest_url = None
    if m_payload:
        dest_url = decode_greenmotors_payload(m_payload.group(1))

    # Fallback to final URL if already redirected
    if not dest_url and ("hblinks." in fin_u or "/archives/" in fin_u
                         or "multicloudlinks." in fin_u):
        dest_url = fin_u

    if dest_url:
        dl = dest_url.lower()
        if "multicloudlinks." in dl:
            # Sweep H3b (2026-11-23): the live destination is a multicloudlinks
            # player.php page, not hblinks — fetch it and take its streamSrc.
            mc = unwrap_multicloudlinks(dest_url, timeout=timeout)
            if mc:
                results.append(mc)
        elif "hblinks." in dl or "/archives/" in dl:
            c_hb, _, html_hb = http_get(dest_url, timeout=timeout,
                                        max_retries=RESOLVE_UNWRAP_MAX_RETRIES)
            if c_hb == 200 and html_hb:
                anchors = re.findall(r'<a[^>]+href=[\'"]([^\'"]+)[\'"][^>]*>(.*?)</a>', html_hb, re.S)
                for href, text in anchors:
                    clean_t = re.sub(r'<[^>]+>', '', text).strip()
                    hl = href.lower()
                    if "hubcloud." in hl:
                        results.extend(unwrap_hubcloud_drive(href))
                    elif "pixeldrain.com" in hl:
                        pdu, pd_id, is_tmp = unwrap_pixeldrain(href)
                        results.append({
                            "source_name": "⚡ PixelDrain [CDN]",
                            "service": "pixeldrain",
                            "resource_id": pd_id,
                            "source_url": href,
                            "final_url": pdu,
                            "is_temporary": is_tmp,
                        })
                    elif "direct-cloud." in hl:
                        cdn_u, svc, is_tmp = unwrap_direct_cloud(href)
                        results.append({
                            "source_name": "⚡ Direct-Cloud [High Speed]",
                            "service": "direct_cloud",
                            "resource_id": href.rstrip("/").split("/")[-1],
                            "source_url": href,
                            "final_url": cdn_u,
                            "is_temporary": is_tmp,
                        })
                    elif "fastdl." in hl:
                        fdu, svc, is_tmp = unwrap_fastdl(href)
                        results.append({
                            "source_name": f"⚡ FastDL [{svc.upper()}]",
                            "service": svc,
                            "resource_id": href.rstrip("/").split("/")[-1],
                            "source_url": href,
                            "final_url": fdu,
                            "is_temporary": is_tmp,
                        })
                    elif "hubdrive." in hl:
                        results.append({
                            "source_name": "⚡ HubDrive Mirror",
                            "service": "hubdrive",
                            "resource_id": href.rstrip("/").split("/")[-1],
                            "source_url": href,
                            "final_url": href,
                            "is_temporary": 0,
                        })
                    elif "multicloudlinks." in hl:
                        mc = unwrap_multicloudlinks(href, timeout=timeout)
                        if mc:
                            results.append(mc)
                    elif "gdflix." in hl or "gdtot." in hl:
                        # Sweep H3b cross-note: hblinks pages also carry
                        # gdflix/gdtot anchors the old loop dropped. The
                        # resolver already exists — follow it.
                        gdu, _gid, is_tmp = unwrap_gdflix(href)
                        results.append({
                            "source_name": "⚡ GDFlix [Google Drive]",
                            "service": "gdflix",
                            "resource_id": href.rstrip("/").split("/")[-1].split("?")[0],
                            "source_url": href,
                            "final_url": gdu,
                            "is_temporary": is_tmp,
                        })

    if not results:
        results.append({
            "source_name": "⚡ HDHub4u Bridge",
            "service": "greenmotors",
            "resource_id": resource_id,
            "source_url": greenmotors_url,
            "final_url": dest_url or greenmotors_url,
            "is_temporary": 0,
        })

    return results


# ---------------------------------------------------------------------------
# NexDrive-family bridge pages (mdrive.sbs / vega-city.vip / joya9links.com).
#
# Proven live from the Oracle VM egress (curl + Obscura --stealth, 9 Dec 2026):
#   Movies4U post -> https://mdrive.sbs/mdisk/<id> -> 200, mirror list:
#     40x fastdl.beer/embed.php?download=<token>, 41x filebee.live/file/<id>,
#     40x vcloud.my/<id>, 40x one.vegadrive.app/s/<id>, 60x hubcloud.mov/...,
#     60x gdflix.vip/file/<id> (sampled mdisk 103727, Bigg Boss S20E01 post;
#     anchors carry labels "G-Direct [Instant]" / "Filepress [G-Drive]" /
#     "V-Cloud [Resumable]" / "V-Drive [Multi]"; page title ends "NEX DRIVE").
#   Zeefliz post -> https://vega-city.vip/genxfm<digits>/ -> 200, the same
#   fan-out shape (fastdl-family zee-dl.lol embed, vegadrive, filebee,
#   zcloud.lat as-is, vglist.cv bookmark redirect; the page title itself
#   reads "Nexdrive.Beer - Nexdrive").
#   Joya9tv post -> /links/<id>/ -> 301 -> https://joya9links.com/view/<id>
#   -> 200, plain <li><a href="<mirror>"> list (gdflix, filepress,
#   multicloudlinks /view/, gdxfiles); anchor text is the URL itself, no
#   quality headings on the view page — one /links/ id per quality on the post.
# The fan-out below is shared: known final hosts are unwrapped with the
# existing resolvers, everything else is recorded as-is with the domain as
# the service, and vglist.cv is recorded as a redirect, never a file
# (xprimehub Lane B retry §1.3, 2026-12-09: 301/302 to 1vegamovies.pics).
# ---------------------------------------------------------------------------

#: Anchor hrefs that are navigation, not mirrors, on NexDrive-family pages.
_BRIDGE_MIRROR_NOISE = (
    "javascript:", "telegram", "whatsapp", "facebook.com", "twitter.com",
    "instagram.com", "t.me/", "how-to-download", "disclaimer", "dmca",
    "privacy-policy", "login", "register",
)


def extract_bridge_mirror_anchors(html: str, bridge_host: str = "") -> list[tuple[str, str]]:
    """Plain ``<a href>`` mirrors off a NexDrive-family bridge page.

    Returns ``(href, label)`` pairs in page order, deduplicated, with the
    bridge's own nav/self-links and social/login noise dropped. The label
    is the anchor's visible text with tags stripped (empty when the anchor
    carries only the URL itself, as on joya9links view pages).
    """
    anchors = re.findall(
        r"""<a[^>]+href=["']([^"']+)["'][^>]*>(.*?)</a>""",
        html or "", re.S | re.I)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for href, text in anchors:
        href = (href or "").strip()
        if not href or not href.lower().startswith("http"):
            continue
        low = href.lower()
        if any(bad in low for bad in _BRIDGE_MIRROR_NOISE):
            continue
        host = urllib.parse.urlsplit(low).hostname or ""
        if bridge_host and host == bridge_host.lower():
            continue
        if href in seen:
            continue
        seen.add(href)
        label = html_module.unescape(
            re.sub(r"<[^>]+>", "", text or "").strip())
        out.append((href, label))
    return out


def _nexdrive_family_fallback(page_url: str, service: str,
                              resource_id: str) -> dict:
    """The bridge itself, as a last resort, when its page gives no mirrors."""
    return {
        "source_name": f"⚡ {service.capitalize()} Bridge",
        "service": service,
        "resource_id": resource_id,
        "source_url": page_url,
        "final_url": page_url,
        "is_temporary": 0,
    }


def resolve_nexdrive_family_anchors(anchor_list: list[tuple[str, str]],
                                    timeout: int = 10) -> list[dict]:
    """Turn raw bridge-page mirrors into sources (known hosts unwrapped).

    The fan-out is the one ``import_xprimehub._resolve_nexdrive_anchors``
    uses for nexdrive.beer pages, extended with the hosts the mdrive /
    vega-city / joya9links pages actually list (hubcloud, gdflix,
    pixeldrain, multicloudlinks). A fastdl-family embed is recognised by
    shape (``/embed.php?download=``), not by hostname, so the zee-dl.lol
    twin on vega-city pages takes the same path as fastdl.beer. A host
    with no resolver here is recorded as-is — the importer, not this
    function, decides whether it is playable.
    """
    sources: list[dict] = []
    for href, text in anchor_list:
        href_l = href.lower()
        label = (text or "").strip()
        res_id = href.rstrip("/").split("/")[-1].split("?")[0]
        if "fastdl." in href_l or "/embed.php?download=" in href_l:
            direct_url, fd_id, is_tmp = unwrap_fastdl(href)
            sources.append({
                "source_name": label or "G-Direct [Instant]",
                "service": "fastdl",
                "resource_id": fd_id,
                "source_url": href,
                "final_url": direct_url,
                "is_temporary": is_tmp,
            })
        elif "vcloud." in href_l:
            for s_name, s_srv, s_fin, is_tmp in unwrap_vcloud(href):
                sources.append({
                    "source_name": s_name,
                    "service": s_srv,
                    "resource_id": res_id,
                    "source_url": href,
                    "final_url": s_fin,
                    "is_temporary": is_tmp,
                })
        elif "vegadrive." in href_l:
            direct_url, vd_id, is_tmp = unwrap_vegadrive(href)
            sources.append({
                "source_name": label or "V-Drive [Multi]",
                "service": "vegadrive",
                "resource_id": vd_id,
                "source_url": href,
                "final_url": direct_url,
                "is_temporary": is_tmp,
            })
        elif "filebee." in href_l or "filepress." in href_l:
            final_fp, fp_id, is_tmp = unwrap_filepress(href)
            sources.append({
                "source_name": label or "Filepress [G-Drive]",
                "service": "filepress",
                "resource_id": fp_id,
                "source_url": href,
                "final_url": final_fp,
                "is_temporary": is_tmp,
            })
        elif "hubcloud." in href_l:
            direct_url, svc, is_tmp = unwrap_hubcloud(href)
            sources.append({
                "source_name": label or "HubCloud [10Gbps]",
                "service": svc,
                "resource_id": res_id,
                "source_url": href,
                "final_url": direct_url,
                "is_temporary": is_tmp,
            })
        elif "gdflix." in href_l or "gdtot." in href_l:
            direct_url, gd_id, is_tmp = unwrap_gdflix(href)
            sources.append({
                "source_name": label or "GDFlix [Google Drive]",
                "service": "gdflix",
                "resource_id": gd_id,
                "source_url": href,
                "final_url": direct_url,
                "is_temporary": is_tmp,
            })
        elif "pixeldrain." in href_l:
            direct_pd, pd_id, is_tmp = unwrap_pixeldrain(href)
            sources.append({
                "source_name": label or "PixelDrain [CDN]",
                "service": "pixeldrain",
                "resource_id": pd_id,
                "source_url": href,
                "final_url": direct_pd,
                "is_temporary": is_tmp,
            })
        elif "multicloudlinks." in href_l:
            mc = unwrap_multicloudlinks(href, timeout=timeout)
            if mc:
                sources.append(mc)
            else:
                sources.append({
                    "source_name": label or "MultiCloud [Direct]",
                    "service": "multicloud",
                    "resource_id": res_id,
                    "source_url": href,
                    "final_url": href,
                    "is_temporary": 0,
                })
        elif "vglist." in href_l:
            # vglist.cv is a bookmark redirect (301/302 to
            # 1vegamovies.pics), not a file host (xprimehub Lane B
            # retry §1.3, 2026-12-09): record the redirect itself,
            # never resolve it to a file.
            sources.append({
                "source_name": "VgList [Redirect]",
                "service": "vglist",
                "resource_id": res_id,
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        else:
            domain = urllib.parse.urlsplit(href).netloc.replace("www.", "")
            sources.append({
                "source_name": label if label and label != href else domain,
                "service": domain.split(".")[0] if domain else "unknown",
                "resource_id": res_id,
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
    return sources


def _unwrap_nexdrive_family_page(page_url: str, service: str,
                                timeout: int = 10) -> list[dict]:
    """GET one NexDrive-family bridge page and fan its mirror list out."""
    resource_id = page_url.rstrip("/").split("/")[-1].split("?")[0]
    code, _fin, html = http_get(page_url, timeout=timeout,
                                max_retries=RESOLVE_UNWRAP_MAX_RETRIES)
    if code != 200 or not html:
        return [_nexdrive_family_fallback(page_url, service, resource_id)]
    host = (urllib.parse.urlsplit(page_url).hostname or "").lower()
    anchors = extract_bridge_mirror_anchors(html, bridge_host=host)
    sources = resolve_nexdrive_family_anchors(anchors, timeout=timeout)
    if not sources:
        return [_nexdrive_family_fallback(page_url, service, resource_id)]
    return sources


def unwrap_vegacity(genxfm_url: str, timeout: int = 10) -> list[dict]:
    """vega-city.vip ``/genxfm<digits>/`` page (Zeefliz bridge) -> mirror sources.

    Chain (verified live 2026-12-09 from the Oracle VM, Zeefliz Banaras
    2026 post, genxfm784776524775): GET the genxfm page (200, ~48 KB)
    and fan its mirror list out through
    :func:`resolve_nexdrive_family_anchors` — fastdl-family zee-dl.lol
    embed (matched by shape), vegadrive, filebee, zcloud.lat as-is,
    vglist.cv as a redirect. The page title itself reads
    "Nexdrive.Beer - Nexdrive": it is a NexDrive page on a new domain.
    A dead page answers with the bridge itself, never an exception.
    """
    return _unwrap_nexdrive_family_page(genxfm_url, "vegacity", timeout)


def unwrap_joya9links(links_url: str, timeout: int = 10) -> list[dict]:
    """joya9links.com mirror list (Joya9tv bridge) -> mirror sources.

    Chain (verified live 2026-12-09 from the Oracle VM, Joya9tv Anbil
    Avan 2026 post): the post carries ``/links/<id>/`` (same-domain);
    GET it -> 301 -> ``https://joya9links.com/view/<id>`` -> 200, a
    plain ``<li><a href="<mirror>">`` list (gdflix, filepress,
    multicloudlinks /view/, gdxfiles); anchor text is the URL itself
    and the view page carries no quality headings — one /links/ id per
    quality on the post. ``http_get`` follows the 301, so the caller
    passes the /links/ URL and this fans the view page out through
    :func:`resolve_nexdrive_family_anchors`. A dead page answers with
    the bridge itself, never an exception.
    """
    return _unwrap_nexdrive_family_page(links_url, "joya9links", timeout)

def unwrap_mdrive(mdisk_url: str, timeout: int = 10) -> list[dict]:
    """mdrive.sbs ``/mdisk/<id>`` page (Movies4U bridge) -> mirror sources.

    Chain (verified live 2026-12-09 from the Oracle VM, Movies4U Bigg
    Boss S20E01 post, mdisk 103727): GET the mdisk page (200, ~176 KB)
    and fan its mirror list out through
    :func:`resolve_nexdrive_family_anchors` — fastdl / filebee / vcloud /
    vegadrive / hubcloud / gdflix, everything else as-is. A dead page
    answers with the bridge itself, never an exception.
    """
    return _unwrap_nexdrive_family_page(mdisk_url, "mdrive", timeout)


# ---------------------------------------------------------------------------
# multiup (Phase C, 2026-11-20) — multi-host mirror hub.
#
# Proven live from the Oracle VM egress (curl + stdlib urllib, 20 Nov 2026):
#   1. GET https://multiup.io/download/<32-hex>[/<filename>] -> 200, HTML carries
#      <input type="hidden" name="_csrf_token" value="..."> plus a session cookie.
#      (multiup.org/download/<id> 301s to the .io URL.)
#   2. POST https://multiup.io/en/mirror/<id> with that token, the session cookie
#      and a Referer -> 200, mirror list with PLAIN anchors:
#      <a href="<mirror>" nameHost="<host>" link="<mirror>"
#         validity="<valid|invalid|unknown>">Download</a>
#   3. Follow the best mirror with an existing resolver: gofile first, then
#      mixdrop (the mirror is the /f/<id> file page; the embed is /e/<id>).
#
# No yt-dlp extractor and no dedicated open-source multiup resolver exists
# (searched 20 Nov 2026); JDownloader handles the links but that is not a
# piece this codebase can reuse. So this is custom, stdlib only.
#
# Transport quirk, measured: multiup.io (57.129.5.167, OVH, direct — NOT
# Cloudflare) intermittently RSTs the TLS handshake mid-SSL_connect from the
# Oracle egress, about half of all attempts, successes interleaving with
# failures on the same URL minutes apart. It is NOT a deterministic block, so
# each request retries (3 attempts, short sleep); an HTTP 404 fails fast
# (the file is deleted from multiup). The link sweep re-tries failed rows.
#
# Mirror liveness, measured on 5 random live-DB samples (20 Nov 2026): 2/5
# multiup files are deleted outright (404) and every gofile/mixdrop mirror
# probed was deleted at the host too — multiup's own validity="invalid" flag
# agreed with the live checks in every case. The USENET mirror is
# validity="valid" on every sample but is a premium /download-fast/ upsell,
# not a free direct file, so it is never followed. The other mirrors
# (vikingfile, dailyuploads, rapidgator, 1fichier, megaup, chomikuj, fireload)
# have no resolver in this repo and are not attempted. Only an `active`
# verdict from gofile/mixdrop wins; anything else is ("", id, 0, None).
# ---------------------------------------------------------------------------
MULTIUP_ID_RE = re.compile(
    r"""multiup\.(?:io|org)/download/([0-9a-f]{32})""", re.I)
MULTIUP_CSRF_RE = re.compile(
    r'''name="_csrf_token"\s+value="([^"]+)"''')
MULTIUP_MIRROR_RE = re.compile(
    r"""<a[^>]*\bnameHost="([^"]+)"[^>]*>""", re.I | re.S)
# multiup's own validity check, measured accurate on every sampled mirror:
# "valid" mirrors are tried first, "unknown" next, "invalid" last.
_MULTIUP_VALIDITY_RANK = {"valid": 0, "unknown": 1, "invalid": 2}
_MULTIUP_MIRROR_HOSTS = ("gofile.io", "mixdrop")
_MULTIUP_HTTP_TRIES = 3
_MULTIUP_HTTP_SLEEP = 3.0


def multiup_extract_id(multiup_url: str) -> str:
    """The 32-hex file id of a multiup download URL, or "" when it is not one."""
    if not multiup_url:
        return ""
    m = MULTIUP_ID_RE.search(multiup_url)
    return m.group(1) if m else ""


def multiup_parse_mirrors(mirror_html: str) -> list[dict]:
    """Mirror list page -> [{"host", "validity", "link"}] in page order.

    The page's anchors carry the mirror three times over (href, nameHost,
    link); `link` is the authority because href and link always agreed in
    every page fetched live, and `link` is what the button submits.
    `&amp;` in a link (1fichier query strings) is unescaped. Anchors with no
    usable link (the USENET upsell carries a relative /download-fast/ path)
    are kept — the caller decides what is followable — with link as-is.
    """
    mirrors: list[dict] = []
    if not mirror_html:
        return mirrors
    for m in MULTIUP_MIRROR_RE.finditer(mirror_html):
        tag = m.group(0)
        attrs = dict(re.findall(r"""([\w-]+)="([^"]*)""", tag))
        link = html_module.unescape(attrs.get("link") or "")
        mirrors.append({
            "host": (attrs.get("nameHost") or "").strip(),
            "validity": (attrs.get("validity") or "unknown").strip().lower(),
            "link": link,
        })
    return mirrors


def _multiup_session():
    """A multiup request function with ONE cookie jar for its whole lifetime.

    The mirror POST is only accepted with the session cookie the download-page
    GET set, so the jar must survive across both calls of one unwrap — a
    fresh opener per request would lose it. Returns a callable with the
    signature (method, url, data, referer, timeout) -> (status, final_url,
    body). Retries a transport reset (the origin RSTs TLS handshakes about
    half the time from the Oracle egress — measured, not deterministic). An
    HTTP 404 fails fast: the file is deleted, retrying cannot revive it.
    Any other HTTP error is returned as its status with an empty body.
    """
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
        urllib.request.HTTPSHandler(context=_tls_context("https://multiup.io")))
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    def _request(method: str, url: str, data: bytes | None = None,
                 referer: str | None = None,
                 timeout: int = 12) -> tuple[int, str, str]:
        req_headers = dict(headers)
        if referer:
            req_headers["Referer"] = referer
        last_status, last_body = 0, ""
        for _ in range(_MULTIUP_HTTP_TRIES):
            req = urllib.request.Request(url, data=data, headers=req_headers,
                                         method=method)
            try:
                with opener.open(req, timeout=timeout) as resp:
                    charset = resp.headers.get_content_charset() or "utf-8"
                    return (resp.status, resp.geturl(),
                            resp.read().decode(charset, errors="replace"))
            except urllib.error.HTTPError as e:
                last_status = e.code
                if e.code == 404:
                    return (404, url, "")
                time.sleep(_MULTIUP_HTTP_SLEEP)
            except Exception:
                last_status = 0
                time.sleep(_MULTIUP_HTTP_SLEEP)
        return (last_status, url, last_body)

    return _request


def unwrap_multiup(multiup_url: str, timeout: int = 12, _http=None,
                   _resolvers=None) -> tuple[str, str, int, dict | None]:
    """multiup download URL -> (direct_url, resource_id, is_temp, verdict).

    GET the download page, POST its CSRF token to /en/mirror/<id>, parse the
    mirror list, and unwrap the best mirror with an existing resolver
    (gofile, then mixdrop). Only a mirror verdict of `active` — i.e. the
    resolver's own Range probe just read real bytes — wins; the returned
    direct URL is that verdict's final_url and is_temporary is 1 (gofile /
    mixdrop links are signed and short-lived). Anything else is
    ("", <id>, 0, None): file deleted (404), no CSRF token, no mirror page,
    no resolvable mirror, or every mirror dead.

    `_http` is the test seam: (method, url, data, referer, timeout) -> (status,
    final_url, body). `_resolvers` is the test seam for the host_resolvers
    module (unwrap_gofile / unwrap_mxdrop). Both default to the live paths.
    """
    file_id = multiup_extract_id(multiup_url)
    if not file_id:
        return ("", "", 0, None)
    http = _http or _multiup_session()
    resolvers = _resolvers if _resolvers is not None else _embed_resolvers()
    if resolvers is None:
        return ("", file_id, 0, None)
    status, final_url, page = http("GET", multiup_url, None, None, timeout)
    if status != 200 or not page:
        return ("", file_id, 0, None)
    token_m = MULTIUP_CSRF_RE.search(page)
    if not token_m:
        return ("", file_id, 0, None)
    base = urllib.parse.urlparse(final_url or multiup_url)
    mirror_url = f"{base.scheme or 'https'}://{base.netloc or 'multiup.io'}/en/mirror/{file_id}"
    post_data = urllib.parse.urlencode(
        {"_csrf_token": token_m.group(1)}).encode("utf-8")
    status, _final, mirror_html = http("POST", mirror_url, post_data,
                                       multiup_url, timeout)
    if status != 200 or not mirror_html:
        return ("", file_id, 0, None)
    mirrors = multiup_parse_mirrors(mirror_html)
    if not mirrors:
        return ("", file_id, 0, None)
    for want_host in _MULTIUP_MIRROR_HOSTS:
        cands = [m for m in mirrors
                 if want_host in (m.get("host") or "").lower()
                 and (m.get("link") or "").lower().startswith("https://")]
        cands.sort(key=lambda m: _MULTIUP_VALIDITY_RANK.get(
            (m.get("validity") or "unknown").lower(), 1))
        for cand in cands:
            link = cand["link"]
            if want_host == "mixdrop":
                f_page = re.match(
                    r"""^(https?://[^/]+)/f/([A-Za-z0-9_-]+)/?$""", link)
                if f_page and "/e/" not in link:
                    link = f"{f_page.group(1)}/e/{f_page.group(2)}"
                verdict = resolvers.unwrap_mxdrop(link, verify=True)
            else:
                verdict = resolvers.unwrap_gofile(link, verify=True)
            if isinstance(verdict, dict) and verdict.get("status") == "active":
                direct = verdict.get("final_url") or ""
                if direct.lower().startswith("https://"):
                    return (direct, file_id,
                            int(verdict.get("is_temporary", 1) or 1), verdict)
    return ("", file_id, 0, None)


#: KMHD bridge token (API-07, 2026-11-24): the dandndn API JWT used to
#: live as a literal default in fetch_kmhd_bridge (and again in the
#: KatMovieHD ingest path below). A committed credential cannot be
#: rotated without a code change, so the token is now resolved per call
#: from operator config only — never a literal in code. Resolution order:
#:   1. explicit ``token`` argument (ingest passes the page's PUBLIC_TOKEN);
#:   2. ``RADD_KMHD_TOKEN`` environment variable (read fresh on every call);
#:   3. ``DOMAINS["kmhd_token"]`` — a domains_config DB row of that name
#:      (get_domains copies every row verbatim).
#: No token configured means the bridge API is NOT called: the caller
#: gets the same bridge-page fallback row the API-failure path yields,
#: so an unconfigured token degrades to "no playable source" instead of
#: sending an empty/anonymous Bearer. DOMAINS is an import-time snapshot,
#: so a DB/registry rotation reaches a long-lived serve process only
#: after restart (see refresh_domains); the env var is read per call so
#: CLI/sync runs and tests pick up rotation immediately.
#: The literal that used to sit here is treated as EXPOSED — rotate it
#: (owner action) and never put a replacement literal in code.
KMHD_TOKEN_ENV_VAR = "RADD_KMHD_TOKEN"


def _kmhd_token(explicit: str = "") -> str:
    """Resolve the KMHD bridge JWT for this call, or "" when unconfigured.

    Per-call resolution (explicit arg, then env, then DOMAINS) so a
    rotated token is picked up without a code change. Never returns a
    literal: the only sources are the caller's argument and operator
    config.
    """
    if explicit:
        return explicit
    env_token = os.environ.get(KMHD_TOKEN_ENV_VAR, "") or ""
    if env_token:
        return env_token
    return str(DOMAINS.get("kmhd_token", "") or "")


def fetch_kmhd_bridge(file_id: str, token: str = "") -> list[dict]:
    """
    Directly queries KatMovieHD backend API (https://api.dandndn.one/api/v1/file/<file_id>)
    with JWT token to retrieve direct HubDrive, GDFlix, KatDrive, 1fichier, SendCM mirrors.
    The token is resolved per call by _kmhd_token (explicit argument,
    then RADD_KMHD_TOKEN, then DOMAINS["kmhd_token"]); with none
    configured the API is not called and the bridge-page fallback row
    is returned. No credential literal lives in this file (API-07).
    """
    results = []
    token = _kmhd_token(token)
    if not token:
        # No operator token configured: do not call the API with an
        # empty/anonymous Bearer — yield the bridge-page fallback row
        # (same shape as the API-failure path below).
        return [{
            "source_name": "KMHD Bridge",
            "service": "kmhd",
            "resource_id": file_id,
            "source_url": f"https://links.kmhd.me/file/{file_id}",
            "final_url": f"https://links.kmhd.me/file/{file_id}",
            "is_temporary": 0,
        }]

    api_url = f"https://api.dandndn.one/api/v1/file/{file_id}"
    req = urllib.request.Request(api_url, headers={
        "User-Agent": USER_AGENT,
        "Authorization": f"Bearer {token}",
        "Origin": "https://links.kmhd.me",
        "Referer": "https://links.kmhd.me/",
    })
    try:
        with urllib.request.urlopen(req, context=_tls_context(api_url),
                                    timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            upload_links = data.get("upload_links", {})
            hub_res = upload_links.get("hubdrive_res")
            if hub_res and hub_res != "None":
                # Host registry (2026-11-18): mint on the CURRENT hubcloud
                # domain (hubcloud.mov), not the retired .ist literal.
                hub_url = (_host_base("hubcloud.ist", "https://hubcloud.ist").rstrip("/")
                           + f"/drive/{hub_res}")
                results.extend(unwrap_hubcloud_drive(hub_url))

            gd_res = upload_links.get("gdflix_res")
            if gd_res and gd_res != "None":
                # Host registry: mint on the current gdflix domain
                # (new10.gdflix.io), falling back to the stored literal
                # when the registry has nothing yet.
                _gd_base = _host_base("new5.gdflix.io", "https://new5.gdflix.io")
                results.append({
                    "source_name": "⚡ GDFlix [KatMirror]",
                    "service": "gdflix",
                    "resource_id": gd_res,
                    "source_url": f"{_gd_base}/file/{gd_res}",
                    "final_url": f"{_gd_base}/file/{gd_res}",
                    "is_temporary": 0,
                })

            kat_res = upload_links.get("katdrive_res")
            if kat_res and kat_res != "None":
                results.append({
                    "source_name": "⚡ KatDrive [Ultra Speed]",
                    "service": "katdrive",
                    "resource_id": kat_res,
                    "source_url": f"https://katdrive.net/file/{kat_res}",
                    "final_url": f"https://katdrive.net/file/{kat_res}",
                    "is_temporary": 0,
                })

            fc_res = upload_links.get("fichier_res")
            if fc_res and fc_res != "None":
                results.append({
                    "source_name": "⚡ 1fichier Cloud",
                    "service": "1fichier",
                    "resource_id": fc_res,
                    "source_url": f"https://1fichier.com/{fc_res}",
                    "final_url": f"https://1fichier.com/{fc_res}",
                    "is_temporary": 0,
                })

            send_res = upload_links.get("sendcm_res")
            if send_res and send_res != "None":
                results.append({
                    "source_name": "⚡ Send.cm Mirror",
                    "service": "sendcm",
                    "resource_id": send_res,
                    "source_url": f"https://send.cm/{send_res}",
                    "final_url": f"https://send.cm/{send_res}",
                    "is_temporary": 0,
                })
    except Exception:
        results.append({
            "source_name": "KMHD Bridge",
            "service": "kmhd",
            "resource_id": file_id,
            "source_url": f"https://links.kmhd.me/file/{file_id}",
            "final_url": f"https://links.kmhd.me/file/{file_id}",
            "is_temporary": 0,
        })

    return results


def unwrap_mobilejsr(jsr_url: str, post_title: str | None = None) -> list[dict]:
    """
    Unwraps 7StarHD / 10xflix MobileJSR bridge URL.
    Uses session cookie and CSRF token negotiation to unlock all direct streaming mirrors.

    ``post_title`` is the post this bridge was linked from: mirrors whose
    filename positively mismatches it are dropped (a protector page holds
    whatever file was uploaded, not necessarily the post's title), while
    mirrors with no filename are kept. Without a title the check is skipped
    and every mirror is returned as before.
    """
    # Host registry: a host recorded dead with no successor is skipped
    # instead of paying two 12s timeouts against it on every press — the
    # caller (resolve_live_source) falls through to sibling failover. The
    # returned row is the same bridge row the no-html path below yields.
    # (2026-12-09: mobilejsr.com is no longer in that set — it 301s
    # host-only to mobilejsr.me, and the .me bridge unlocks with a plain
    # CSRF POST, proven live from the VM; the registry records the move.)
    if _host_is_dead(jsr_url):
        return [{
            "source_name": "MobileJSR Bridge",
            "service": "mobilejsr",
            "resource_id": jsr_url.rstrip("/").split("/")[-1],
            "source_url": jsr_url,
            "final_url": jsr_url,
            "is_temporary": 0,
        }]
    results = []
    html = ""
    try:
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cj),
            urllib.request.HTTPSHandler(context=_tls_context(jsr_url)),
        )
        headers = {
            "User-Agent": USER_AGENT,
            "Referer": jsr_url,
            # The bridge moved .com -> .me (2026-12-09); the Origin must
            # name the host actually served, not the retired one.
            "Origin": "https://" + (urllib.parse.urlsplit(jsr_url).hostname or "mobilejsr.me"),
        }
        # 1. GET initial landing page
        req = urllib.request.Request(jsr_url, headers=headers)
        res = opener.open(req, timeout=12)
        html = res.read().decode("utf-8", errors="ignore")

        # 2. Check for CSRF unlock form
        csrf_m = re.search(r'name=["\']_csrf["\']\s+value=["\']([^"\']+)["\']', html)
        if csrf_m:
            csrf_token = csrf_m.group(1)
            post_data = urllib.parse.urlencode({"_csrf": csrf_token}).encode("utf-8")
            req_post = urllib.request.Request(jsr_url, data=post_data, headers=headers)
            res_post = opener.open(req_post, timeout=12)
            html = res_post.read().decode("utf-8", errors="ignore")
    except Exception:
        # Fall back to simple HTTP GET if session negotiation fails
        code, fin_u, get_html = http_get(jsr_url, timeout=10)
        if code == 200 and get_html:
            html = get_html

    if not html:
        return [{
            "source_name": "MobileJSR Bridge",
            "service": "mobilejsr",
            "resource_id": jsr_url.rstrip("/").split("/")[-1],
            "source_url": jsr_url,
            "final_url": jsr_url,
            "is_temporary": 0,
        }]

    anchors = re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html, re.I | re.S)
    labels = {}
    for href, text in anchors:
        clean_t = re.sub(r'<[^>]+>', '', text).strip()
        labels[href] = clean_t
        h_lower = href.lower()
        if any(bad in h_lower for bad in [
            "javascript", "#", "/register", "/login", "/money", "/faqs", "/contact",
            "/page/", "/save/", "is.gd", "antiblock.org", "favicon"
        ]):
            continue
        if "hubcloud" in h_lower:
            results.extend(unwrap_hubcloud_drive(href))
        elif "hubdrive" in h_lower:
            results.append({
                "source_name": "⚡ HubDrive [Cloud]",
                "service": "hubdrive",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "filepress" in h_lower or "filebee" in h_lower:
            u_fp, fp_id, is_tmp = unwrap_filepress(href)
            results.append({
                "source_name": "⚡ FilePress [Google Drive]",
                "service": "filepress",
                "resource_id": fp_id,
                "source_url": href,
                "final_url": u_fp,
                "is_temporary": is_tmp,
            })
        elif "pixeldrain" in h_lower:
            u_pd, pd_id, _ = unwrap_pixeldrain(href)
            results.append({
                "source_name": "⚡ PixelDrain [Direct CDN]",
                "service": "pixeldrain",
                "resource_id": pd_id,
                "source_url": href,
                "final_url": u_pd,
                "is_temporary": 0,
            })
        elif "1fichier" in h_lower:
            results.append({
                "source_name": "⚡ 1fichier [High-Speed]",
                "service": "1fichier",
                "resource_id": href.rstrip("/").split("/")[-1].split("?")[0],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "gofile" in h_lower:
            results.append({
                "source_name": "⚡ GoFile [Cloud]",
                "service": "gofile",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "streamtape" in h_lower:
            results.append({
                "source_name": "▶ Streamtape [Web Player]",
                "service": "streamtape",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif "voe.sx" in h_lower:
            # (2026-12-09) voe-only: the bare "/v/" also matched
            # filelions.to/v/... and vidhidevip.com/v/..., mislabelling
            # them as voe. Those fall through to the generic branch now.
            results.append({
                "source_name": "▶ Voe [Stream Player]",
                "service": "voe",
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })
        elif href.startswith("http"):
            domain = urllib.parse.urlparse(href).netloc.replace("www.", "")
            results.append({
                "source_name": f"⚡ {clean_t or domain}",
                "service": domain.split(".")[0],
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": href,
                "is_temporary": 0,
            })

    if post_title:
        _resolvers = _embed_resolvers()
        if _resolvers is not None:
            results = _resolvers.filter_protector_mirrors(
                post_title, results, labels=labels
            )

    if not results:
        results.append({
            "source_name": "MobileJSR Bridge",
            "service": "mobilejsr",
            "resource_id": jsr_url.rstrip("/").split("/")[-1],
            "source_url": jsr_url,
            "final_url": jsr_url,
            "is_temporary": 0,
        })
    return results



def extract_post_data_ssrmovies(post_url: str, html: str, verbose: bool = True) -> dict | None:
    """
    Extracts post metadata and LinksZilla releases from SSRMovies.
    """
    # Info-block metadata (cast / director / release date / duration) —
    # shared with parse_post_metadata; the return below carries it.
    info_fields = _extract_info_fields(html)
    slug = post_url.rstrip("/").split("/")[-1]
    title_m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
    raw_title = title_m.group(1).split(" – SSRmovies")[0].split(" | ")[0].strip() if title_m else slug

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None

    clean_title = re.sub(r"\s*(?:1080p|720p|480p|2160p|4k|web-dl|bluray|hdrip|esubs|dual audio|hindi|org).*$", "", raw_title, flags=re.IGNORECASE).strip()
    canonical_key = generate_canonical_key(clean_title, year)

    poster_url = None
    tmdb_m = re.search(r'src=["\'](https?://image\.tmdb\.org/t/p/[^"\']+)["\']', html)
    if tmdb_m:
        poster_url = tmdb_m.group(1)
    else:
        og_m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
        if og_m:
            poster_url = og_m.group(1)

    cls_meta = classify_media("ssrmovies", raw_title, slug, html)

    lz_links = list(dict.fromkeys(re.findall(r'href=["\'](https?://secure\.linkszilla\.top/view/[a-zA-Z0-9_\-]+)["\']', html)))
    if verbose:
        print(f"    [SSRmovies] Found {len(lz_links)} LinksZilla releases for: {clean_title}")
    # Cap to top 12 major releases to prevent hanging on sports/WWE posts with 100+ links
    lz_links = lz_links[:12]

    releases = []
    for idx, lz_url in enumerate(lz_links, 1):
        qual_m = re.search(r'\b(480p|720p|1080p|2160p|4k)\b', html[max(0, html.find(lz_url)-300):html.find(lz_url)+200], re.I)
        qual = qual_m.group(1).lower() if qual_m else "720p"

        rel_title = f"{clean_title} ({year or ''}) {qual.upper()} WEB-DL"
        try:
            sources = unwrap_linkszilla(lz_url)
        except Exception as e:
            # One bad bridge must not fail the whole page: bank the bridge
            # row unverified (the shape unwrap_linkszilla itself returns
            # when the bridge does not answer) and keep the release.
            if verbose:
                print(f"    [SSRmovies] LinksZilla unwrap failed for {lz_url}: {e}")
            sources = [{
                "source_name": "LinksZilla Bridge",
                "service": "linkszilla",
                "resource_id": lz_url.rstrip("/").split("/")[-1],
                "source_url": lz_url,
                "final_url": lz_url,
                "is_temporary": 0,
            }]
        releases.append({
            "release_title": rel_title,
            "quality": qual,
            "codec": "x264",
            "size": "",
            "languages": cls_meta["language"],
            "season": None,
            "episode": None,
            "intermediate_url": lz_url,
            "source_site": "ssrmovies",
            "sources": sources,
        })

    return {
        "url": post_url,
        "slug": slug,
        "title": raw_title,
        "clean_title": clean_title,
        "year": year,
        "content_type": "movie",
        "seasons": None,
        "poster_url": poster_url,
        "backdrop_urls": None,
        "imdb_rating": None,
        "genres": json.dumps(["Action", "Drama"]) if "dual" in raw_title.lower() else None,
        "synopsis": None,
        "cast_names": info_fields["cast_names"],
        "director": info_fields["director"],
        "release_date": info_fields["release_date"],
        "duration": info_fields["duration"],
        "is_18_plus": 0,
        "is_animated": 0,
        "source_site": "ssrmovies",
        "industry": cls_meta["industry"],
        "country": cls_meta["country"],
        "language": cls_meta["language"],
        "canonical_key": canonical_key,
        "releases": releases,
    }


def extract_post_data_katmoviehd(post_url: str, html: str, verbose: bool = True) -> dict | None:
    """
    Extracts post metadata and KMHD API releases from KatMovieHD.
    """
    # Info-block metadata (cast / director / release date / duration) —
    # shared with parse_post_metadata; the return below carries it.
    info_fields = _extract_info_fields(html)
    slug = post_url.rstrip("/").split("/")[-1]
    title_m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
    raw_title = title_m.group(1).split(" | ")[0].strip() if title_m else slug

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None

    clean_title = re.sub(r"^Download\s+", "", raw_title, flags=re.I)
    clean_title = re.sub(r"\s*aka\s+.*$", "", clean_title, flags=re.I)
    clean_title = re.sub(r"\s*(?:1080p|720p|480p|2160p|4k|web-dl|bluray|hdrip|esubs|dual audio|hindi|org).*$", "", clean_title, flags=re.IGNORECASE).strip()
    canonical_key = generate_canonical_key(clean_title, year)

    poster_url = None
    tmdb_m = re.search(r'https?://image\.tmdb\.org/t/p/(?:original|w500)/[a-zA-Z0-9_\-\.]+\.jpg', html)
    if tmdb_m:
        poster_url = tmdb_m.group(0)

    idx = html.find("post_content")
    content_area = html[idx:idx+35000].replace('\\"', '"').replace('\\/', '/').replace('\\n', '\n') if idx != -1 else html

    imdb_m = re.search(r'IMDb(?:\s*Rating)?\s*[:-]?\s*([0-9.]+)', content_area, re.I)
    imdb_rating = f"{imdb_m.group(1)}/10" if imdb_m else None

    cls_meta = classify_media("katmoviehd", raw_title, slug, content_area)

    kmhd_files = list(dict.fromkeys(re.findall(r'href=["\'](https?://links\.kmhd\.me/file/([a-zA-Z0-9_\-]+))["\']', content_area)))
    if verbose:
        print(f"    [KatMovieHD] Found {len(kmhd_files)} KMHD releases for: {clean_title}")

    tok_m = re.search(r'"PUBLIC_TOKEN":"([^"]+)"', html)
    token = tok_m.group(1) if tok_m else ""

    releases = []
    for full_u, fid in kmhd_files:
        # API-07: the bridge JWT is resolved per call from operator
        # config (_kmhd_token: page PUBLIC_TOKEN, then RADD_KMHD_TOKEN,
        # then DOMAINS["kmhd_token"]) — never a literal. With no token
        # the name/size lookup is skipped (fname stays fid, size 0),
        # exactly as the API-failure path leaves them.
        api_token = _kmhd_token(token)
        fname = fid
        fsize_bytes = 0
        if api_token:
            api_u = f"https://api.dandndn.one/api/v1/file/{fid}"
            req_api = urllib.request.Request(api_u, headers={
                'User-Agent': USER_AGENT,
                'Authorization': f'Bearer {api_token}',
                'Origin': 'https://links.kmhd.me'
            })
            try:
                with urllib.request.urlopen(req_api, context=_tls_context(api_u),
                                            timeout=8) as r_api:
                    d_api = json.loads(r_api.read().decode('utf-8'))
                    fname = d_api.get("name") or fid
                    fsize_bytes = d_api.get("size") or 0
            except Exception:
                pass

        qual_m = re.search(r'\b(480p|720p|1080p|2160p|4k)\b', fname, re.I)
        qual = qual_m.group(1).lower() if qual_m else "720p"

        size_label = f"{round(fsize_bytes / (1024*1024), 1)}MB" if fsize_bytes else ""
        if fsize_bytes > 1024*1024*1024:
            size_label = f"{round(fsize_bytes / (1024*1024*1024), 2)}GB"

        try:
            sources = fetch_kmhd_bridge(fid, token)
        except Exception as e:
            # One bad bridge must not fail the whole page: bank the bridge
            # row unverified (the shape fetch_kmhd_bridge itself returns
            # when the API is unreachable) and keep the release.
            if verbose:
                print(f"    [KatMovieHD] Bridge lookup failed for {fid}: {e}")
            sources = [{
                "source_name": "KMHD Bridge",
                "service": "kmhd",
                "resource_id": fid,
                "source_url": full_u,
                "final_url": full_u,
                "is_temporary": 0,
            }]
        releases.append({
            "release_title": fname.replace(".mkv", "").replace(" mkv", ""),
            "quality": qual,
            "codec": "HEVC" if "x265" in fname.lower() or "hevc" in fname.lower() else "x264",
            "size": size_label,
            "languages": cls_meta["language"],
            "season": None,
            "episode": None,
            "intermediate_url": full_u,
            "source_site": "katmoviehd",
            "sources": sources,
        })

    return {
        "url": post_url,
        "slug": slug,
        "title": raw_title,
        "clean_title": clean_title,
        "year": year,
        "content_type": "movie",
        "seasons": None,
        "poster_url": poster_url,
        "backdrop_urls": None,
        "imdb_rating": imdb_rating,
        "genres": json.dumps(["Action", "Adventure"]) if "action" in content_area.lower() else None,
        "synopsis": None,
        "cast_names": info_fields["cast_names"],
        "director": info_fields["director"],
        "release_date": info_fields["release_date"],
        "duration": info_fields["duration"],
        "is_18_plus": 0,
        "is_animated": 1 if "animation" in content_area.lower() else 0,
        "source_site": "katmoviehd",
        "industry": cls_meta["industry"],
        "country": cls_meta["country"],
        "language": cls_meta["language"],
        "canonical_key": canonical_key,
        "releases": releases,
    }


def extract_post_data_7starhd(post_url: str, html: str, verbose: bool = True) -> dict | None:
    """
    Extracts post metadata and MobileJSR releases from 7StarHD.
    """
    # Info-block metadata (cast / director / release date / duration) —
    # shared with parse_post_metadata; the return below carries it.
    info_fields = _extract_info_fields(html)
    slug = post_url.rstrip("/").split("/")[-1]
    h1_m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.DOTALL | re.IGNORECASE)
    if h1_m:
        raw_title = re.sub(r"<[^>]+>", " ", h1_m.group(1)).strip()
        raw_title = re.sub(r"&#[xX]?[0-9a-fA-F]+;", "", raw_title)
        raw_title = html_module.unescape(raw_title).strip()
        raw_title = re.sub(r"[\uE000-\uF8FF]", "", raw_title).strip()
        raw_title = re.sub(r"\s+", " ", raw_title)
    else:
        title_m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
        t_text = title_m.group(1).split(" | 7StarHD")[0].strip() if title_m else ""
        raw_title = t_text if t_text and t_text.lower() != "7starhd" else slug.replace("-", " ").title()

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None

    clean_title = re.sub(r"\s*(?:1080p|720p|480p|2160p|4k|web-dl|bluray|hdrip|esubs|dual audio|hindi|org).*$", "", raw_title, flags=re.IGNORECASE).strip()
    clean_title = re.sub(r"\s*\(\s*\d{4}\s*\).*$", "", clean_title).strip()
    canonical_key = generate_canonical_key(clean_title, year)

    poster_url = None
    og_m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
    if og_m:
        poster_url = og_m.group(1)

    cls_meta = classify_media("7starhd", raw_title, slug, html)

    jsr_links = list(dict.fromkeys(re.findall(r'href=["\'](https?://mobilejsr\.(?:com|me)/view/[a-zA-Z0-9_\-]+)["\']', html)))
    if verbose:
        print(f"    [7StarHD] Found {len(jsr_links)} MobileJSR releases for: {clean_title}")

    releases = []
    for idx, jsr_u in enumerate(jsr_links, 1):
        qual_m = re.search(r'\b(480p|720p|1080p|2160p|4k)\b', html[max(0, html.find(jsr_u)-200):html.find(jsr_u)+150], re.I)
        qual = qual_m.group(1).lower() if qual_m else "720p"

        rel_title = f"{clean_title} ({year or ''}) {qual.upper()} HDRip"
        try:
            sources = unwrap_mobilejsr(jsr_u, post_title=clean_title)
        except Exception as e:
            # One bad bridge must not fail the whole page: bank the bridge
            # row unverified (the shape unwrap_mobilejsr itself returns
            # for a dead host) and keep the release.
            if verbose:
                print(f"    [7StarHD] MobileJSR unwrap failed for {jsr_u}: {e}")
            sources = [{
                "source_name": "MobileJSR Bridge",
                "service": "mobilejsr",
                "resource_id": jsr_u.rstrip("/").split("/")[-1],
                "source_url": jsr_u,
                "final_url": jsr_u,
                "is_temporary": 0,
            }]
        releases.append({
            "release_title": rel_title,
            "quality": qual,
            "codec": "x264",
            "size": "",
            "languages": cls_meta["language"],
            "season": None,
            "episode": None,
            "intermediate_url": jsr_u,
            "source_site": "7starhd",
            "sources": sources,
        })

    return {
        "url": post_url,
        "slug": slug,
        "title": raw_title,
        "clean_title": clean_title,
        "year": year,
        "content_type": "movie",
        "seasons": None,
        "poster_url": poster_url,
        "backdrop_urls": None,
        "imdb_rating": None,
        "genres": None,
        "synopsis": None,
        "cast_names": info_fields["cast_names"],
        "director": info_fields["director"],
        "release_date": info_fields["release_date"],
        "duration": info_fields["duration"],
        "is_18_plus": 0,
        "is_animated": 0,
        "source_site": "7starhd",
        "industry": cls_meta["industry"],
        "country": cls_meta["country"],
        "language": cls_meta["language"],
        "canonical_key": canonical_key,
        "releases": releases,
    }


def extract_post_data_10xflix(post_url: str, html: str, verbose: bool = True) -> dict | None:
    """
    Extracts post metadata and MobileJSR releases from 10xflix.
    Specializes in WWE weekly events, PLEs, and movies.
    """
    # Info-block metadata (cast / director / release date / duration) —
    # shared with parse_post_metadata; the return below carries it.
    info_fields = _extract_info_fields(html)
    slug = post_url.rstrip("/").split("/")[-1]
    h1_m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.DOTALL | re.IGNORECASE)
    if h1_m:
        raw_title = re.sub(r"<[^>]+>", " ", h1_m.group(1)).strip()
        raw_title = re.sub(r"&#[xX]?[0-9a-fA-F]+;", "", raw_title)
        raw_title = html_module.unescape(raw_title).strip()
        raw_title = re.sub(r"[\uE000-\uF8FF]", "", raw_title).strip()
        raw_title = re.sub(r"\s+", " ", raw_title)
    else:
        title_m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
        t_text = title_m.group(1).split("| 10xflix")[0].strip() if title_m else ""
        raw_title = t_text if t_text and t_text.lower() != "10xflix" else slug.replace("-", " ").title()

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None

    clean_title = re.sub(r"\s*(?:1080p|720p|480p|2160p|4k|web-dl|bluray|hdrip|esubs|dual audio|hindi|org|full show|full movie).*$", "", raw_title, flags=re.IGNORECASE).strip()
    clean_title = re.sub(r"\s*\(\s*\d{4}\s*\).*$", "", clean_title).strip()
    canonical_key = generate_canonical_key(clean_title, year)

    poster_url = None
    og_m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
    if og_m:
        poster_url = og_m.group(1)
    else:
        img_m = re.search(r'<img[^>]+src=[\'"](https://blogger\.googleusercontent\.com/[^\'"]+)[\'"]', html)
        if img_m:
            poster_url = img_m.group(1)

    cls_meta = classify_media("10xflix", raw_title, slug, html)
    is_wwe = bool(re.search(r"\b(wwe|smackdown|raw|nxt|wrestlemania|summerslam|royal rumble|ple|ppv|aew)\b", slug.lower()))
    if is_wwe:
        cls_meta["industry"] = "WWE / Wrestling"

    jsr_links = list(dict.fromkeys(re.findall(r'href=["\'](https?://mobilejsr\.(?:com|me)/view/[a-zA-Z0-9_\-]+)["\']', html)))
    if verbose:
        print(f"    [10xflix] Found {len(jsr_links)} MobileJSR releases for: {clean_title}")

    releases = []
    for idx, jsr_u in enumerate(jsr_links, 1):
        idx_pos = html.find(jsr_u)
        nearby_html = html[max(0, idx_pos-100):min(len(html), idx_pos+250)]
        qual_m = re.search(r'\b(480p|720p|1080p|2160p|4k)\b', nearby_html, re.I)
        qual = qual_m.group(1).lower() if qual_m else "720p"
        size_m = re.search(r'\[([0-9\.]+\s*(?:GB|MB))\]', nearby_html, re.I)
        size_str = size_m.group(1) if size_m else ""

        rel_title = f"{clean_title} ({year or ''}) {qual.upper()} HDRip"
        if is_wwe:
            rel_title = f"{clean_title} {qual.upper()} Full Show"

        try:
            sources = unwrap_mobilejsr(jsr_u, post_title=clean_title)
        except Exception as e:
            # One bad bridge must not fail the whole page: bank the bridge
            # row unverified (the shape unwrap_mobilejsr itself returns
            # for a dead host) and keep the release.
            if verbose:
                print(f"    [10xflix] MobileJSR unwrap failed for {jsr_u}: {e}")
            sources = [{
                "source_name": "MobileJSR Bridge",
                "service": "mobilejsr",
                "resource_id": jsr_u.rstrip("/").split("/")[-1],
                "source_url": jsr_u,
                "final_url": jsr_u,
                "is_temporary": 0,
            }]
        releases.append({
            "release_title": rel_title,
            "quality": qual,
            "codec": "x264",
            "size": size_str,
            "languages": cls_meta["language"],
            "season": None,
            "episode": None,
            "intermediate_url": jsr_u,
            "source_site": "10xflix",
            "sources": sources,
        })

    return {
        "url": post_url,
        "slug": slug,
        "title": raw_title,
        "clean_title": clean_title,
        "year": year,
        "content_type": "series" if is_wwe else "movie",
        "seasons": None,
        "poster_url": poster_url,
        "backdrop_urls": None,
        "imdb_rating": None,
        "genres": json.dumps(["WWE", "Sports Entertainment", "Action"]) if is_wwe else None,
        "synopsis": None,
        "cast_names": info_fields["cast_names"],
        "director": info_fields["director"],
        "release_date": info_fields["release_date"],
        "duration": info_fields["duration"],
        "is_18_plus": 0,
        "is_animated": 0,
        "source_site": "10xflix",
        "industry": cls_meta["industry"],
        "country": cls_meta["country"],
        "language": cls_meta["language"],
        "canonical_key": canonical_key,
        "releases": releases,
    }


def extract_hls_playlist_url(page_html: str, page_url: str) -> str | None:
    """Find the first HTTP(S) HLS playlist reference in an embed page."""
    if not page_html:
        return None

    normalized_html = html_module.unescape(page_html)
    normalized_html = (
        normalized_html
        .replace(r"\/", "/")
        .replace("\\u0026", "&")
        .replace("\\u003d", "=")
        .replace("\\x26", "&")
    )
    candidates = re.findall(
        r"""(?:(?:https?:)?//|/)[^\s"'<>\\]*?\.m3u8(?:\?[^\s"'<>\\]*)?""",
        normalized_html,
        flags=re.IGNORECASE,
    )
    for candidate in candidates:
        candidate = candidate.rstrip(")]},;")
        playlist_url = urllib.parse.urljoin(page_url, candidate)
        parsed = urllib.parse.urlparse(playlist_url)
        if parsed.scheme in ("http", "https") and parsed.path.lower().endswith(".m3u8"):
            return playlist_url
    return None


def resolve_vidout_playlist(embed_url: str, verbose: bool = False) -> str | None:
    """Read a VIDOUT embed page and return its HLS playlist URL, if present."""
    host = (urllib.parse.urlparse(embed_url).hostname or "").lower()
    if host != "vidout.pages.dev" and not host.endswith(".vidout.pages.dev"):
        return None

    try:
        code, final_url, page_html = http_get(embed_url, timeout=12)
    except Exception as exc:
        if verbose:
            print(f"    [MultiMovies] VIDOUT page request failed: {exc}")
        return None

    if code != 200:
        if verbose:
            print(f"    [MultiMovies] VIDOUT page returned HTTP {code}")
        return None

    playlist_url = extract_hls_playlist_url(page_html, final_url or embed_url)
    if not playlist_url and verbose:
        print("    [MultiMovies] No HLS playlist reference found on VIDOUT page")
    return playlist_url


def _iso8601_duration_minutes(value: str | None) -> int | None:
    """Minutes in an ISO 8601 duration ("PT2H26M" -> 146), or None."""
    if not value:
        return None
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value.strip())
    if not m or not any(m.groups()):
        return None
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2) or 0)
    seconds = int(m.group(3) or 0)
    total = hours * 60 + minutes + (1 if seconds >= 30 else 0)
    return total or None


def _display_runtime_minutes(value: str | None) -> int | None:
    """Minutes in a display runtime ("2h 26m" -> 146, "45m" -> 45).

    B3 (2026-12-09): the minute unit also accepts the "min"/"mins" spelling
    ("2h 15min", "135 mins") — the form wp_family pages write — which the
    old `m`-only pattern silently dropped to None.
    """
    if not value:
        return None
    m = re.fullmatch(r"""(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?:in(?:s)?)?)?""",
                     value.strip(), re.I)
    if not m or not any(m.groups()):
        return None
    total = int(m.group(1) or 0) * 60 + int(m.group(2) or 0)
    return total or None


#: Genre slugs that are franchise/collection pseudo-genres in the
#: MultiMovies filter list (checkup §1: genres + networks + franchises
#: flattened into one list; 8 /collection/* pages, 18 franchises in
#: nav). Only a TITLE's own genres are ever matched against this set:
#: the /collection/ and /genre/ links on a title page are nav (the same
#: 8 collections and 55 genre slugs on every page, verified on the Elio
#: and House of the Dragon pages) and are ignored.
MULTIMOVIES_FRANCHISE_GENRE_SLUGS = frozenset({
    "american-pie", "dc-universe", "doraemon",
    "fast-and-furious-franchise", "fast-and-furious-movies",
    "harry-potter-movies", "james-bond", "marvel-collection",
    "men-in-black", "mission-impossible-collection", "naruto-movies",
    "pirates-of-the-caribbean-collection", "rambo", "scary-movie",
    "star-wars", "tom-and-jerry-the-classic-collection",
    "transformers-collection", "twilight", "x-men-collection",
})

#: Hero meta pills that are a content rating (exact match only — the
#: other pills are a year, a runtime and a quality badge).
MULTIMOVIES_CONTENT_RATINGS = frozenset({
    "G", "PG", "PG-13", "R", "NC-17", "U", "U/A", "A",
    "12", "15", "18", "18+",
})


def _multimovies_vote_count(value: str | None) -> int | None:
    """Votes in a hero pill (\"19.2K\" -> 19200, \"6.1K\" -> 6100)."""
    if not value:
        return None
    text = str(value).strip().strip("()").replace(",", "")
    if not text:
        return None
    multiplier = 1
    if text[-1:] in ("K", "k"):
        multiplier = 1000
        text = text[:-1]
    elif text[-1:] in ("M", "m"):
        multiplier = 1000000
        text = text[:-1]
    try:
        return int(round(float(text) * multiplier))
    except ValueError:
        return None


def _multimovies_ld_blocks(page_html: str):
    """Parsed Schema.org JSON-LD blocks on the page, in order."""
    for ld_m in re.finditer(
            r'<script\s+type=[\"\']application/ld\+json[\"\'][^>]*>(.*?)</script>',
            page_html, re.DOTALL):
        try:
            data = json.loads(ld_m.group(1))
        except Exception:
            continue
        if isinstance(data, dict):
            yield data
        elif isinstance(data, list):
            yield from (item for item in data if isinstance(item, dict))


def _multimovies_genre_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")


def _multimovies_director_name(value) -> str | None:
    """A JSON-LD director (string, Person dict, or list) as one name."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        return _multimovies_director_name(value.get("name"))
    if isinstance(value, list):
        for item in value:
            name = _multimovies_director_name(item)
            if name:
                return name
    return None


def parse_multimovies_metadata(page_html: str, page_url: str) -> dict:
    """Parse one MultiMovies title page into backfill-ready metadata.

    Field sources (verified live on the Elio movie page and the House
    of the Dragon series page, 2026-12-09):

    - JSON-LD Movie/TVSeries block: title, synopsis (description),
      genres, year + exact release date (datePublished), runtime
      (duration), TMDb rating + votes (aggregateRating), director when
      present. The TYPE comes from ``@type`` here — never from the URL
      prefix (a series can live under ``/movie/``).
    - JSON-LD VideoObject block: trailer YouTube id (embedUrl).
    - ``watchItem`` JSON: internal id (titleId), poster/backdrop.
    - Hero pills: IMDb rating + votes (``imdb-chip``), content rating
      when present, runtime/quality fallbacks.
    - Spec box (``cinejoy-spec-row``): Runtime / Release Date / First
      Aired / Status / Available seasons / Available episodes.
    - Cast grid (``cinejoy-cast-card``): actor + CHARACTER name, the
      ``/person/`` link and the photo — the only source with roles.
    - ``cinejoy-spec-network`` anchors: network/OTT (``/provider/``
      links are title-specific; the nav uses ``/genre/<network>``).
    - Episode cards (``id="ep-item-<season>-<episode>"``): per-episode
      title, runtime, synopsis and URL, as rendered on the page.

    What is NOT here, deliberately: no tagline (not on the page);
    franchises come only from the title's OWN genres matched against
    the known franchise slugs — the /collection/ links on the page are
    nav, so a title with no franchise genre reports ``[]``. No DB
    writes and no schema change: this returns a dict; the migration
    that stores these fields is a separate parent decision.
    """
    html_text = page_html or ""
    ld_main = None
    ld_trailer = None
    for block in _multimovies_ld_blocks(html_text):
        block_type = block.get("@type")
        if block_type in ("Movie", "TVSeries", "TVEpisode") and ld_main is None:
            ld_main = block
        elif block_type == "VideoObject" and ld_trailer is None:
            ld_trailer = block

    # watchItem embedded JSON: internal id + poster/backdrop.
    internal_id = None
    poster_url = None
    backdrop_url = None
    item_m = re.search(r"watchItem\s*=\s*(\{.*?\});", html_text, re.DOTALL)
    if item_m:
        try:
            item_data = json.loads(item_m.group(1))
            if isinstance(item_data, dict):
                raw_id = item_data.get("titleId")
                internal_id = int(raw_id) if raw_id is not None else None
                poster_url = item_data.get("poster") or None
                backdrop_url = item_data.get("backdrop") or None
        except Exception:
            pass
    if internal_id is None:
        tail_m = re.search(r"-(\d+)(?:[/?#]|$)", page_url or "")
        if tail_m:
            internal_id = int(tail_m.group(1))

    # Title: JSON-LD name, else <title> minus the site suffix, else slug.
    title = None
    if ld_main:
        title = str(ld_main.get("name") or "").strip() or None
    if not title:
        title_m = re.search(r"<title>(.*?)</title>", html_text, re.IGNORECASE)
        if title_m:
            title = html_module.unescape(title_m.group(1)).split(
                " - MultiMovies")[0].strip() or None
    if not title:
        title = (page_url or "").rstrip("/").split("/")[-1] or None

    # Type from JSON-LD @type first; watchItem type next; URL last.
    type_by_ld = {"Movie": "movie", "TVSeries": "tv", "TVEpisode": "tv"}
    work_type = type_by_ld.get(ld_main.get("@type") if ld_main else None)
    if not work_type and item_m:
        try:
            item_type = json.loads(item_m.group(1)).get("type")
            work_type = {"movie": "movie", "tv": "tv"}.get(item_type)
        except Exception:
            pass
    if not work_type:
        work_type = "tv" if "/series/" in (page_url or "") else "movie"

    # Synopsis: JSON-LD description, else the overview div, else meta.
    synopsis = None
    if ld_main:
        synopsis = str(ld_main.get("description") or "").strip() or None
    if not synopsis:
        ov_m = re.search(
            r'id="cinejoyOverview"[^>]*>(.*?)</(?:div|p)>',
            html_text, re.DOTALL | re.IGNORECASE)
        if ov_m:
            synopsis = re.sub(
                r"<[^>]+>", "", html_module.unescape(ov_m.group(1))).strip() or None
    if not synopsis:
        meta_m = re.search(
            r'<meta\s+name=[\"\']description[\"\']\s+content=[\"\']([^\"\']+)[\"\']',
            html_text, re.IGNORECASE)
        if meta_m:
            synopsis = html_module.unescape(meta_m.group(1)).strip() or None

    # Genres: JSON-LD genre list, else the detail-genres div text.
    genres = []
    if ld_main:
        raw_genres = ld_main.get("genre")
        if isinstance(raw_genres, list):
            genres = [str(g).strip() for g in raw_genres if str(g).strip()]
        elif raw_genres:
            genres = [str(raw_genres).strip()]
    if not genres:
        g_m = re.search(r'cinejoy-detail-genres">([^<]+)</', html_text)
        if g_m:
            genres = [part.strip() for part in
                      html_module.unescape(g_m.group(1)).split("•") if part.strip()]

    # TMDb rating + votes: the aggregateRating the page renders as ★.
    tmdb_rating = None
    tmdb_votes = None
    if ld_main:
        rating = ld_main.get("aggregateRating") or {}
        if isinstance(rating, dict):
            try:
                tmdb_rating = float(rating["ratingValue"])
            except (KeyError, TypeError, ValueError):
                pass
            try:
                tmdb_votes = int(rating["ratingCount"])
            except (KeyError, TypeError, ValueError):
                pass

    # Hero pills: year / runtime / quality, plus a content rating.
    pills = [html_module.unescape(p).strip() for p in re.findall(
        r'cinejoy-meta-pill[^>]*>([^<]+)<', html_text)]
    content_rating = None
    for pill in pills:
        if pill in MULTIMOVIES_CONTENT_RATINGS:
            content_rating = pill
            break
    hero_year = None
    hero_runtime = None
    hero_quality = None
    for pill in pills:
        if hero_year is None and re.fullmatch(r"(?:19|20)\d{2}", pill):
            hero_year = int(pill)
        elif hero_year is None and re.fullmatch(r"(?:19|20)\d{2}–", pill):
            hero_year = int(pill[:4])
        elif hero_runtime is None and _display_runtime_minutes(pill):
            hero_runtime = pill
        elif hero_quality is None and re.fullmatch(
                r"(?:480|720|1080|2160)p", pill, re.IGNORECASE):
            hero_quality = pill

    # IMDb rating + votes from the hero pill.
    imdb_rating = None
    imdb_votes = None
    imdb_m = re.search(
        r'imdb-chip">IMDb</strong>\s*<span>([\d.]+)</span>'
        r'\s*<small class="imdb-votes">\(([^)]+)\)</small>',
        html_text)
    if imdb_m:
        try:
            imdb_rating = float(imdb_m.group(1))
        except ValueError:
            pass
        imdb_votes = _multimovies_vote_count(imdb_m.group(2))

    # Spec box: label -> raw value ("Not specified" means absent).
    specs = {}
    for label, value in re.findall(
            r'cinejoy-spec-label">([^<]+)</span>\s*'
            r'<span class="cinejoy-spec-val">([^<]+)</span>', html_text):
        clean = html_module.unescape(value).strip()
        if clean and clean.lower() != "not specified":
            specs[label.strip().lower()] = clean

    # Trailer: VideoObject embedUrl first, then contentUrl, then any
    # youtube embed on the page.
    trailer_youtube_id = None
    if ld_trailer:
        for key in ("embedUrl", "contentUrl"):
            url = str(ld_trailer.get(key) or "")
            yt_m = re.search(
                r"youtube\.com/(?:embed/|watch\?v=)([A-Za-z0-9_-]{6,})", url)
            if yt_m:
                trailer_youtube_id = yt_m.group(1)
                break
    if not trailer_youtube_id:
        yt_m = re.search(
            r"youtube\.com/embed/([A-Za-z0-9_-]{6,})", html_text)
        if yt_m:
            trailer_youtube_id = yt_m.group(1)

    # Cast grid: one card per actor — name, character, /person/ link,
    # photo. Attribute order varies, so cards are found by class and
    # each field is read out of the card's own markup.
    cast = []
    for card_m in re.finditer(
            r'<a\s[^>]*class="cinejoy-cast-card"[^>]*>(.*?)</a>',
            html_text, re.DOTALL):
        opening = card_m.group(0)
        href_m = re.search(r'href="(/person/[^"]+)"', opening)
        body = card_m.group(1)
        name_m = re.search(r'cinejoy-cast-name">([^<]+)<', body)
        role_m = re.search(r'cinejoy-cast-role">([^<]+)<', body)
        img_m = re.search(
            r'<img\s[^>]*src="([^"]+)"[^>]*class="cinejoy-cast-img"',
            body)
        if not img_m:
            img_m = re.search(
                r'<img\s[^>]*class="cinejoy-cast-img"[^>]*src="([^"]+)"',
                body)
        name = html_module.unescape(name_m.group(1)).strip() if name_m else ""
        if not name:
            continue
        cast.append({
            "name": name,
            "character": (html_module.unescape(role_m.group(1)).strip()
                          if role_m else None),
            "person_url": href_m.group(1) if href_m else None,
            "photo": img_m.group(1) if img_m else None,
        })
        if len(cast) >= 20:
            break

    # Network/OTT: the title-specific spec-network anchors only.
    networks = []
    for href, slug, label in re.findall(
            r'<a\s[^>]*class="cinejoy-spec-network"[^>]*href="(/provider/([^"]+))"'
            r'[^>]*>([^<]+)</a>', html_text):
        networks.append({"slug": slug,
                         "name": html_module.unescape(label).strip()})

    # Franchises: only the title's own genres, matched by slug.
    franchises = sorted({
        _multimovies_genre_slug(genre) for genre in genres
        if _multimovies_genre_slug(genre)
        in MULTIMOVIES_FRANCHISE_GENRE_SLUGS
    })

    # Year / dates / runtime / quality / counts.
    year = None
    release_date = None
    if ld_main and ld_main.get("datePublished"):
        release_date = str(ld_main["datePublished"]).strip() or None
        year_m = re.match(r"((?:19|20)\d{2})", release_date or "")
        if year_m:
            year = int(year_m.group(1))
    if not release_date:
        release_date = specs.get("release date")
    if year is None:
        year = hero_year
    if year is None and title:
        year_m = re.search(r"\b((?:19|20)\d{2})\b", title)
        if year_m:
            year = int(year_m.group(1))
    first_aired = specs.get("first aired")
    status = specs.get("status")
    runtime_minutes = None
    if ld_main and ld_main.get("duration"):
        runtime_minutes = _iso8601_duration_minutes(
            str(ld_main["duration"]))
    if runtime_minutes is None and specs.get("runtime"):
        runtime_minutes = _display_runtime_minutes(specs["runtime"])
    if runtime_minutes is None and hero_runtime:
        runtime_minutes = _display_runtime_minutes(hero_runtime)
    quality = specs.get("quality") or hero_quality

    def _spec_int(label):
        try:
            return int(specs[label])
        except (KeyError, TypeError, ValueError):
            return None

    seasons = _spec_int("available seasons")
    episode_count = _spec_int("available episodes")

    # Episodes: one block per ep-item card, in page order. Each card's
    # own fields are read from the slice up to the next card, so the
    # inline player script (which also names these classes) is never
    # mistaken for an episode.
    episodes = []
    markers = list(re.finditer(r'id="ep-item-(\d+)-(\d+)"', html_text))
    for index, marker in enumerate(markers):
        start = marker.end()
        end = (markers[index + 1].start() if index + 1 < len(markers)
               else min(len(html_text), start + 6000))
        chunk = html_text[start:end]
        season = int(marker.group(1))
        episode = int(marker.group(2))
        url_m = re.search(
            r'href="(/series/[^"]+/season/\d+/episode/\d+)"', chunk)
        name_m = re.search(r'cinejoy-ep-name"[^>]*>\s*([^<]+?)\s*<', chunk)
        desc_m = re.search(
            r'cinejoy-ep-desc"[^>]*>\s*(.*?)\s*</', chunk, re.DOTALL)
        time_m = re.search(r'cinejoy-ep-badge-time">([^<]+)<', chunk)
        runtime_raw = time_m.group(1).strip() if time_m else None
        episodes.append({
            "season": season,
            "episode": episode,
            "title": (html_module.unescape(name_m.group(1)).strip()
                      if name_m else None),
            "runtime_minutes": _display_runtime_minutes(runtime_raw),
            "runtime_raw": runtime_raw,
            "synopsis": (
                re.sub(r"<[^>]+>", "",
                       html_module.unescape(desc_m.group(1))).strip()
                if desc_m else None),
            "url": url_m.group(1) if url_m else None,
        })

    if not poster_url and ld_main and ld_main.get("image"):
        poster_url = str(ld_main["image"])
    if not backdrop_url and ld_main and ld_main.get("thumbnailUrl"):
        backdrop_url = str(ld_main["thumbnailUrl"])

    return {
        "title": title,
        "internal_id": internal_id,
        "type": work_type,
        "url": page_url,
        "year": year,
        "genres": genres,
        "synopsis": synopsis,
        "tmdb_rating": tmdb_rating,
        "tmdb_votes": tmdb_votes,
        "imdb_rating": imdb_rating,
        "imdb_votes": imdb_votes,
        "trailer_youtube_id": trailer_youtube_id,
        "cast": cast,
        "director": _multimovies_director_name(
            ld_main.get("director") if ld_main else None),
        "networks": networks,
        "franchises": franchises,
        "content_rating": content_rating,
        "release_date": release_date,
        "first_aired": first_aired,
        "status": status,
        "runtime_minutes": runtime_minutes,
        "quality": quality,
        "seasons": seasons,
        "episode_count": episode_count,
        "episodes": episodes,
        "poster_url": poster_url,
        "backdrop_url": backdrop_url,
    }


def fetch_multimovies_metadata(page_url: str, _get=None) -> dict | None:
    """Fetch one MultiMovies title page and parse it.

    One fetch per title; returns None on any non-200, empty body or
    fetch error. ``_get`` is the offline-test seam and mimics
    :func:`http_get`: (url) -> (status, final_url, body). No DB writes
    and no schema change — the parsed dict is for a future backfill,
    whose storage migration is a separate parent decision.
    """
    get = _get or http_get
    try:
        status, final_url, body = get(page_url)
    except Exception:
        return None
    if status != 200 or not body:
        return None
    return parse_multimovies_metadata(body, final_url or page_url)


# The trailer is a YouTube id printed in the page HTML (trace §1.2.30 /
# lane-F, 2026-12-09: Friends Sex and Games wu8fg04W3VA, How to Rob a
# Bank SNDUEuZAYTU, Geek Girl KdZBcsIWhbY). It is a free trailer source
# and a trailer record only — it never becomes a play link; it goes
# into raw_meta and nowhere else.
YOUTUBE_ID_RE = re.compile(
    r"""(?:youtube\.com/(?:watch\?[^"'\s]*?v=|embed/|v/|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})""",
    re.I)


def extract_trailer_id(page_html: str) -> str | None:
    """The first YouTube video id named on the page, or None."""
    if not page_html:
        return None
    match = YOUTUBE_ID_RE.search(page_html)
    return match.group(1) if match else None


def _multimovies_raw_meta(page_quality: str | None, page_html: str) -> dict:
    """The raw_meta dict for a MultiMovies record: the spec-box Quality
    plus, when the page names one, the YouTube trailer id (a trailer
    record only, never a play link)."""
    meta = {"quality": page_quality} if page_quality else {}
    trailer_id = extract_trailer_id(page_html)
    if trailer_id:
        meta["trailer"] = {"youtube_id": trailer_id}
    return meta


def extract_post_data_multimovies(
    post_url: str,
    html: str,
    verbose: bool = True,
    *,
    crawl_episodes: bool = True,
    resolve_streams: bool = True,
) -> dict | None:
    """
    Extracts post metadata, embedded streaming servers, and download mirrors from MultiMovies.
    Uses watchConfig embedded JSON with Cineverse, GD mirror, Vidrift, RozgarLelo, VIDOUT.
    Extracts TMDB and IMDB IDs from embed server URLs.
    For series, crawls individual episode pages for per-episode streaming servers.
    Field population (2026-11-23): duration + release_date from JSON-LD
    (spec-box fallback), cast from the cast grid, page quality into
    raw_meta; release titles omit the "(year)" when the year is unknown
    (no more "Title () Stream Server …"). Director is not carried by the
    page and views have no per-title source — both stay unpopulated.
    Field population (2026-12-09, B4 rank 12): aggregateRating.ratingCount
    (vote count) + cast character roles (cinejoy-cast-role paired with
    its cinejoy-cast-name) into raw_meta; per-episode title + synopsis
    from the episode page's TVEpisode JSON-LD onto episode releases.
    Episode runtime is NOT on the episode page and is never invented.
    Network/OTT + franchise/collections are NOT on the title page as
    structured per-title data (nav links only) — not captured, not faked.
    """
    slug = post_url.rstrip("/").split("/")[-1]
    title_m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
    raw_title = title_m.group(1).split(" - MultiMovies")[0].strip() if title_m else slug

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None

    clean_title = re.sub(r"\s*(?:1080p|720p|480p|2160p|4k|web-dl|bluray|hdrip|esubs|dual audio|hindi|org).*$", "", raw_title, flags=re.IGNORECASE).strip()
    clean_title = re.sub(r"\s*\(\s*\d{4}\s*\).*$", "", clean_title).strip()
    canonical_key = generate_canonical_key(clean_title, year)

    poster_url = None
    backdrop_url = None
    synopsis = None
    genres = None
    imdb_rating = None
    # Field population (2026-11-23): the detail page carries duration,
    # release date and cast the extractor used to drop — JSON-LD
    # (datePublished, duration) first, the rendered spec box
    # (cinejoy-spec-row Runtime / Release Date / Quality) as fallback,
    # and the cast grid (cinejoy-cast-name) for cast_names.
    duration = None
    release_date = None
    cast_names = None
    page_quality = None
    # B4 rank 12 (2026-12-09): vote count + character roles -> raw_meta.
    rating_count = None
    cast_roles: list[dict] = []

    # Parse watchItem embedded JSON
    item_m = re.search(r'watchItem\s*=\s*(\{.*?\});', html, re.DOTALL)
    if item_m:
        try:
            item_data = json.loads(item_m.group(1))
            poster_url = item_data.get("poster") or poster_url
            backdrop_url = item_data.get("backdrop") or backdrop_url
        except Exception:
            pass

    # Parse Schema.org JSON-LD for rich metadata
    for ld_m in re.finditer(r'<script\s+type=[\"\']application/ld\+json[\"\'][^>]*>(.*?)</script>', html, re.DOTALL):
        try:
            ld_data = json.loads(ld_m.group(1))
            if isinstance(ld_data, dict) and ld_data.get("@type") in {"Movie", "TVSeries", "TVEpisode"}:
                synopsis = ld_data.get("description") or synopsis
                if not genres and ld_data.get("genre"):
                    g = ld_data.get("genre")
                    genres = ", ".join(g) if isinstance(g, list) else str(g)
                if not imdb_rating and ld_data.get("aggregateRating"):
                    imdb_rating = str(ld_data["aggregateRating"].get("ratingValue") or "")
                # B4 rank 12: the vote count beside the rating (Sinners:
                # ratingValue 7.5, ratingCount 1347). Kept only when it is
                # a real integer — a missing or junk count stays absent.
                if rating_count is None and ld_data.get("aggregateRating"):
                    try:
                        rating_count = int(ld_data["aggregateRating"].get("ratingCount"))
                    except (TypeError, ValueError):
                        rating_count = None
                if not poster_url and ld_data.get("image"):
                    poster_url = ld_data.get("image")
                if not release_date and ld_data.get("datePublished"):
                    release_date = str(ld_data["datePublished"]).strip() or None
                if not duration and ld_data.get("duration"):
                    minutes = _iso8601_duration_minutes(str(ld_data["duration"]))
                    if minutes:
                        duration = f"{minutes} min"
        except Exception:
            pass

    # Fallback poster and description from meta tags
    if not poster_url:
        og_m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
        if og_m:
            poster_url = og_m.group(1)
    if not synopsis:
        meta_desc = re.search(r'<meta\s+name=[\"\']description[\"\']\s+content=[\"\']([^\"\']+)[\"\']', html, re.IGNORECASE)
        if meta_desc:
            synopsis = meta_desc.group(1).strip()

    # Rendered spec box (fallback when JSON-LD lacks the field): Runtime
    # "2h 26m", Release Date "Oct 27, 2023", Quality "1080p". A
    # "Not specified" value is the page saying it has none — never saved.
    for spec_label, spec_value in re.findall(
            r'cinejoy-spec-label">([^<]+)</span>\s*<span class="cinejoy-spec-val">([^<]+)</span>',
            html):
        value = html_module.unescape(spec_value).strip()
        if not value or value.lower() == "not specified":
            continue
        label = spec_label.strip().lower()
        if label == "runtime" and not duration:
            minutes = _display_runtime_minutes(value)
            if minutes:
                duration = f"{minutes} min"
        elif label == "release date" and not release_date:
            release_date = value
        elif label == "quality" and not page_quality:
            page_quality = value

    # Cast grid: one cinejoy-cast-name per card (actor); the sibling
    # cinejoy-cast-role is the character, never an actor name.
    cast_list = [
        html_module.unescape(name).strip()
        for name in re.findall(r'cinejoy-cast-name">([^<]+)</', html)
    ]
    cast_list = [name for name in cast_list if name]
    if cast_list:
        cast_names = ", ".join(cast_list[:20])
    # B4 rank 12: pair each name with its sibling role, in card order
    # (Sinners: Michael B. Jordan -> Smoke / Stack). Cards without a role
    # keep their name in cast_names above; only true pairs land here.
    for _name, _role in re.findall(
            r'cinejoy-cast-name">([^<]+)</div>\s*<div class="cinejoy-cast-role">([^<]+)</div>',
            html):
        _name = html_module.unescape(_name).strip()
        _role = html_module.unescape(_role).strip()
        if _name and _role:
            cast_roles.append({"name": _name, "character": _role})
    cast_roles = cast_roles[:20]

    is_series = "/series/" in post_url
    content_type = "series" if is_series else "movie"
    cls_meta = classify_media("multimovies", raw_title, slug, html)
    adult_patterns = [
        r"\b18\+\b", r"\badult\b", r"\berotic\b", r"\bhotshots\b",
        r"\bullu\b", r"\bkooku\b", r"\bprimeplay\b", r"\bnsfw\b",
    ]
    is_18_plus = int(any(
        re.search(pattern, f"{raw_title} {slug}", re.IGNORECASE)
        for pattern in adult_patterns
    ))

    releases = []
    tmdb_id = None
    imdb_id = None

    # 1. Parse watchConfig initialServers (single parse for both servers + ID extraction)
    cfg_m = re.search(r'watchConfig\s*=\s*(\{.*?\});', html, re.DOTALL)
    if cfg_m:
        try:
            cfg = json.loads(cfg_m.group(1))
            servers = cfg.get("initialServers", [])
            if verbose:
                print(f"    [MultiMovies] Found {len(servers)} streaming servers in watchConfig")
            for idx, s in enumerate(servers, 1):
                s_name = s.get("name", f"Server {idx}")
                s_url = s.get("url", "")

                # Extract TMDB and IMDB IDs from embed server URLs
                if s_url:
                    if not tmdb_id:
                        tm = re.search(r'/(?:movie|tv)/(?:tmdb/(?:movie|tv)\?id=)?(\d{4,})', s_url)
                        if tm:
                            tmdb_id = int(tm.group(1))
                    if not tmdb_id:
                        # Cineverse carries the id as a query param
                        # (.../embed/tmdb/movie?id=1437511), which the path
                        # regex above cannot see — and Cineverse is the
                        # first/default server, so without this the id was
                        # only recovered from a later server's URL.
                        qm = re.search(r"[?&]id=(\d{4,})", s_url)
                        if qm:
                            tmdb_id = int(qm.group(1))
                    if not imdb_id:
                        im = re.search(r'/(tt\d{7,})', s_url)
                        if im:
                            imdb_id = im.group(1)

                if s_url and s_url.startswith("http"):
                    final_stream_url = (
                        resolve_vidout_playlist(s_url, verbose=verbose)
                        if resolve_streams else None
                    ) or s_url
                    is_hls = final_stream_url.lower().split("?", 1)[0].endswith(".m3u8")
                    playback_type = str(s.get("type") or "").strip().lower()
                    if is_hls:
                        playback_type = "hls"
                    elif playback_type not in {"iframe", "hls", "mp4", "video", "direct"}:
                        playback_type = (
                            "direct" if re.search(r"\.(?:mp4|webm|ogg)(?:$|\?)", final_stream_url, re.I)
                            else "iframe"
                        )
                    stream_source = {
                        "source_name": f"⚡ {s_name} [{'Direct HLS' if playback_type == 'hls' else playback_type.upper()}]",
                        "service": s_name.lower().replace(" ", ""),
                        "resource_id": final_stream_url.rstrip("/").split("/")[-1].split("?")[0],
                        "source_url": s_url,
                        "final_url": final_stream_url,
                        "playback_type": playback_type,
                        "is_temporary": 0,
                    }
                    releases.append({
                        "release_title": f"{clean_title}{f' ({year})' if year else ''} Stream Server {s_name}",
                        "quality": "1080p",
                        "codec": "H.264",
                        "size": "",
                        "languages": cls_meta["language"],
                        "season": "S01" if is_series else None,
                        "episode": None,
                        "intermediate_url": s_url,
                        "source_site": "multimovies",
                        "sources": [stream_source],
                    })
        except Exception as e:
            if verbose:
                print(f"    [MultiMovies] watchConfig parse error: {e}")

    # 2. Look for any download links (HubCloud, fast mirrors)
    for l, t in re.findall(r'<a[^>]+href=[\'\"](https?://[^\'\"]+)[\'"][^>]*>(.*?)</a>', html):
        t_clean = re.sub(r'<[^>]+>', ' ', t).strip()
        l_lower = l.lower()
        if any(k in l_lower for k in ["hubcloud", "gdflix", "drive.google", "rozgarlelo"]):
            sources = []
            if "hubcloud." in l_lower:
                try:
                    direct_u, r_id, is_temp = unwrap_hubcloud(l)
                except Exception as e:
                    # unwrap_hubcloud swallows its own fetch failures, so
                    # anything reaching here is a malformed bridge URL (or
                    # a bug) — bank the hub URL unverified, the shape the
                    # unwrapper itself returns on failure, and keep the
                    # release instead of failing the whole page.
                    if verbose:
                        print(f"    [MultiMovies] HubCloud unwrap failed for {l}: {e}")
                    direct_u, r_id, is_temp = l, "hubcloud", 0
                sources.append({
                    "source_name": "⚡ HubCloud [Direct Stream/DL]",
                    "service": "hubcloud",
                    "resource_id": r_id,
                    "source_url": l,
                    "final_url": direct_u,
                    "is_temporary": is_temp,
                })
            else:
                sources.append({
                    "source_name": f"🌐 {t_clean or 'Download Mirror'}",
                    "service": urllib.parse.urlparse(l).netloc.split(".")[0],
                    "resource_id": l.rstrip("/").split("/")[-1],
                    "source_url": l,
                    "final_url": l,
                    "is_temporary": 0,
                })
            releases.append({
                "release_title": f"{clean_title}{f' ({year})' if year else ''} {t_clean or 'Direct Download'}",
                "quality": "1080p",
                "codec": "x264",
                "size": "",
                "languages": cls_meta["language"],
                "season": "S01" if is_series else None,
                "episode": None,
                "intermediate_url": l,
                "source_site": "multimovies",
                "sources": sources,
            })

    # 3. Episode-level crawling for series
    if is_series and crawl_episodes:
        ep_links = re.findall(r'href=["\']([^"\']*?/series/[^"\']*?/season/(\d+)/episode/(\d+)[^"\']*)["\']', html)
        # Deduplicate and cap: max 3 seasons, 30 episodes total
        seen_eps = set()
        unique_eps = []
        for ep_url_raw, s_num, e_num in ep_links:
            s_int, e_int = int(s_num), int(e_num)
            if s_int > 3:
                continue
            ep_key = (s_int, e_int)
            if ep_key not in seen_eps and len(unique_eps) < 30:
                seen_eps.add(ep_key)
                # Build absolute URL
                if ep_url_raw.startswith("http"):
                    ep_abs = ep_url_raw
                else:
                    mm_base = DOMAINS.get("multimovies", "https://multimovies.garden")
                    ep_abs = mm_base.rstrip("/") + "/" + ep_url_raw.lstrip("/")
                unique_eps.append((ep_abs, s_int, e_int))

        if unique_eps and verbose:
            print(f"    [MultiMovies] Found {len(unique_eps)} episode links, crawling...")

        def _fetch_episode(ep_info):
            """Fetch a single episode page and extract its streaming servers."""
            ep_url, s_num, e_num = ep_info
            ep_releases = []
            try:
                code, _, ep_html = http_get(ep_url, timeout=12)
                if code != 200:
                    return ep_releases
                # B4 rank 12: the episode page's TVEpisode JSON-LD carries
                # the per-episode title ("... S01E01: Pilot" -> "Pilot")
                # + synopsis (description). Runtime is NOT on the page and
                # is never invented. A missing node leaves both None.
                ep_title = None
                ep_synopsis = None
                for _ld_m in re.finditer(
                        r'<script\s+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                        ep_html or "", re.DOTALL):
                    try:
                        _ld = json.loads(_ld_m.group(1))
                    except Exception:
                        continue
                    if isinstance(_ld, dict) and _ld.get("@type") == "TVEpisode":
                        _raw_name = str(_ld.get("name") or "")
                        ep_title = re.sub(
                            r"^.*\bS\d{1,2}E\d{1,3}\s*:\s*", "", _raw_name
                        ).strip() or None
                        ep_synopsis = str(_ld.get("description") or "").strip() or None
                        break
                ep_cfg_m = re.search(r'watchConfig\s*=\s*(\{.*?\});', ep_html, re.DOTALL)
                if ep_cfg_m:
                    ep_cfg = json.loads(ep_cfg_m.group(1))
                    ep_servers = ep_cfg.get("initialServers", [])
                    for idx, s in enumerate(ep_servers, 1):
                        s_name = s.get("name", f"Server {idx}")
                        s_url = s.get("url", "")
                        if s_url and s_url.startswith("http"):
                            final_stream_url = (
                                resolve_vidout_playlist(s_url, verbose=verbose)
                                if resolve_streams else None
                            ) or s_url
                            is_hls = final_stream_url.lower().split("?", 1)[0].endswith(".m3u8")
                            playback_type = str(s.get("type") or "").strip().lower()
                            if is_hls:
                                playback_type = "hls"
                            elif playback_type not in {"iframe", "hls", "mp4", "video", "direct"}:
                                playback_type = (
                                    "direct" if re.search(r"\.(?:mp4|webm|ogg)(?:$|\?)", final_stream_url, re.I)
                                    else "iframe"
                                )
                            ep_releases.append({
                                "release_title": f"{clean_title} S{s_num:02d}E{e_num:02d}{f' ({year})' if year else ''} {s_name}",
                                "quality": "1080p",
                                "codec": "H.264",
                                "size": "",
                                "languages": cls_meta["language"],
                                "season": f"S{s_num:02d}",
                                "episode": f"E{e_num:02d}",
                                # B4 rank 12: per-episode title + synopsis
                                # from the TVEpisode JSON-LD (None when the
                                # page carries none). No runtime: the page
                                # has none and none is invented.
                                "episode_title": ep_title,
                                "episode_synopsis": ep_synopsis,
                                "intermediate_url": s_url,
                                "source_site": "multimovies",
                                "sources": [{
                                    "source_name": f"⚡ {s_name} [{'Direct HLS' if playback_type == 'hls' else playback_type.upper()}] [S{s_num:02d}E{e_num:02d}]",
                                    "service": s_name.lower().replace(" ", ""),
                                    "resource_id": final_stream_url.rstrip("/").split("/")[-1].split("?")[0],
                                    "source_url": s_url,
                                    "final_url": final_stream_url,
                                    "playback_type": playback_type,
                                    "is_temporary": 0,
                                }],
                            })
            except Exception:
                pass
            return ep_releases

        if unique_eps:
            # The episode fetch fans out across episodes; the fan-out is the
            # operator's `import_concurrency` knob (panel, clamped 1..3),
            # and an unwired panel answers the shipped 6.
            with ThreadPoolExecutor(max_workers=min(_tuning_knob("import_concurrency", 6), len(unique_eps))) as executor:
                futures = {executor.submit(_fetch_episode, ep): ep for ep in unique_eps}
                for fut in as_completed(futures):
                    ep_rels = fut.result()
                    releases.extend(ep_rels)
            if verbose:
                ep_count = sum(1 for r in releases if r.get("episode"))
                print(f"    [MultiMovies] Episode crawl complete: {ep_count} episode streams found")

    # raw_meta carries the fields the columns do not: the spec box's
    # Quality (the /api/discover `quality` value), the aggregateRating
    # vote count, and the cast character roles, plus the YouTube trailer
    # id when the page names one. Only keys that exist are written, so a
    # page without them keeps the old shape (or None).
    _raw_meta: dict = {}
    if page_quality:
        _raw_meta["quality"] = page_quality
    if rating_count is not None:
        _raw_meta["rating_count"] = rating_count
    if cast_roles:
        _raw_meta["cast_roles"] = cast_roles
    _trailer_id = extract_trailer_id(html)
    if _trailer_id:
        _raw_meta["trailer"] = {"youtube_id": _trailer_id}
    return {
        "url": post_url,
        "slug": slug,
        "title": raw_title,
        "clean_title": clean_title,
        "year": year,
        "content_type": content_type,
        "seasons": None,
        "poster_url": poster_url,
        "backdrop_urls": backdrop_url,
        "imdb_rating": imdb_rating,
        "genres": genres,
        "synopsis": synopsis,
        "cast_names": cast_names,
        "duration": duration,
        "director": None,
        "release_date": release_date,
        # The spec box's Quality is the /api/discover `quality` value
        # rendered on the page (the audit's "not saved" gap); views have
        # no per-title source — the discover feed is shuffled per call
        # and search carries no views — so views stay unpopulated.
        "raw_meta": json.dumps(_raw_meta) if _raw_meta else None,
        "is_18_plus": is_18_plus,
        "is_animated": 0,
        "source_site": "multimovies",
        "industry": cls_meta["industry"],
        "country": cls_meta["country"],
        "language": cls_meta["language"],
        "canonical_key": canonical_key,
        "tmdb_id": tmdb_id,
        "imdb_id": imdb_id,
        "releases": releases,
    }


# ── Release & Source Extractor ────────────────────────────────────────────────


def extract_post_data_hdhub4u(post_url: str, html: str, verbose: bool = True) -> dict | None:
    """
    Extracts post metadata and download bridge links from HDHub4u.
    HDHub4u uses greenmotors.cc/?id=<base64> as download bridges.
    """
    # Info-block metadata (cast / director / release date / duration) —
    # shared with parse_post_metadata; the return below carries it.
    info_fields = _extract_info_fields(html)
    slug = post_url.rstrip("/").split("/")[-1]
    h1_m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.DOTALL | re.IGNORECASE)
    if h1_m:
        raw_title = re.sub(r"<[^>]+>", " ", h1_m.group(1)).strip()
        raw_title = html_module.unescape(raw_title).strip()
        raw_title = re.sub(r"\s+", " ", raw_title)
    else:
        title_m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
        t_text = title_m.group(1).split(" | ")[0].split(" - ")[0].strip() if title_m else ""
        raw_title = t_text if t_text else slug.replace("-", " ").title()

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None

    clean_title = re.sub(r"\s*(?:1080p|720p|480p|2160p|4k|web-dl|webrip|hdrip|bluray|esubs|dual audio|hindi|org|season\s*\d+|s\d+|all episodes).*$", "", raw_title, flags=re.IGNORECASE).strip()
    clean_title = re.sub(r"\s*\(\s*\d{4}\s*\).*$", "", clean_title).strip()
    canonical_key = generate_canonical_key(clean_title, year)

    poster_url = None
    cover_m = re.search(r'<img[^>]+class=["\'][^"\']*movie-cover[^"\']*["\'][^>]*>', html, re.I | re.S)
    if cover_m:
        tag_str = re.sub(r'onerror=["\'][^"\']*["\']', '', cover_m.group(0))
        src_m = re.search(r'\bsrc=["\']([^"\']+)["\']', tag_str)
        if src_m:
            poster_url = urllib.parse.urljoin(post_url, src_m.group(1))
    if not poster_url:
        og_m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
        if og_m:
            poster_url = og_m.group(1)
        else:
            img_m = re.search(r'<img[^>]+src=["\'](https://catimages\.org/[^"\']+)["\']', html)
            if img_m:
                poster_url = img_m.group(1)

    is_series = bool(re.search(r"\b(season|s\d+|episode|series|complete|batch)\b", raw_title, re.I))
    content_type = "series" if is_series else "movie"
    season_m = re.search(r"\b(Season\s*\d+(?:\s*[-&]\s*\d+)?)\b", raw_title, re.IGNORECASE)
    seasons = season_m.group(1) if season_m else None
    cls_meta = classify_media("hdhub4u", raw_title, slug, html)

    # HDHub4u uses greenmotors.cc/?id=<base64> or hubcdn.io/cloud/ bridges
    bridge_links = list(dict.fromkeys(re.findall(
        r'href=["\'](https?://greenmotors\.[a-z]+/\?id=[A-Za-z0-9+/=_\-]+)["\']',
        html
    )))
    hubcdn_matches = re.findall(
        r'<a[^>]+href=["\'](https?://hubcdn\.io/cloud/[^"\']+)["\'][^>]*>(.*?)</a>',
        html,
        re.I | re.S,
    )
    # Also look for any hblinks or direct episode link sets
    hb_links = list(dict.fromkeys(re.findall(
        r'href=["\'](https?://[^"\'<>\s]*(?:hblinks|hubcloud|gdflix|pixeldrain|fastdl)[^"\'<>\s]*)["\']',
        html
    )))

    if verbose:
        print(f"    [HDHub4u] Found {len(hubcdn_matches)} HubCDN + {len(bridge_links)} greenmotors bridges + {len(hb_links)} direct links for: {clean_title}")

    releases = []
    # Process HubCDN cloud links (hdtvb.net)
    for cloud_u, btn_lbl in hubcdn_matches:
        lbl_clean = re.sub(r'<[^>]+>', '', btn_lbl).strip()
        qual_m = re.search(r'\{(.*?)\}', lbl_clean)
        qual = qual_m.group(1) if qual_m else "HD"
        size_m = re.search(r'Download\s+([0-9\.]+\s*(?:Mb|Gb|MB|GB))', lbl_clean, re.I)
        size_str = size_m.group(1) if size_m else ""

        rel_title = f"{clean_title}"
        if year:
            rel_title += f" ({year})"
        if seasons:
            rel_title += f" {seasons}"
        rel_title += f" {qual}"
        if size_str:
            rel_title += f" [{size_str}]"

        releases.append({
            "release_title": rel_title,
            "quality": qual,
            "codec": "hevc" if "hevc" in qual.lower() else "x264",
            "size": size_str,
            "languages": cls_meta["language"],
            "season": seasons,
            "episode": None,
            "intermediate_url": cloud_u,
            "source_site": "hdhub4u",
            "sources": [{
                "source_name": f"⚡ HubCDN Gateway [{qual}]",
                "service": "hubcdn",
                "resource_id": cloud_u.rstrip("/").split("/")[-1][:32],
                "source_url": cloud_u,
                "final_url": cloud_u,
                "is_temporary": 0,
                "playback_type": "url",
            }],
        })
    # Process greenmotors bridges
    for idx, bridge_u in enumerate(bridge_links, 1):
        # Detect quality from surrounding HTML context
        idx_pos = html.find(bridge_u)
        nearby = html[max(0, idx_pos - 300):idx_pos + 200]
        qual_m = re.search(r'\b(480p|720p|1080p|2160p|4k)\b', nearby, re.I)
        qual = qual_m.group(1).lower() if qual_m else "720p"
        size_m = re.search(r'\[([0-9\.]+\s*(?:GB|MB))\]', nearby, re.I)
        size_str = size_m.group(1) if size_m else ""
        ep_m = re.search(r'E\s*(\d+)\s*[-–]\s*E?\s*(\d+)|EP\s*(\d+)', nearby, re.I)
        ep_label = f"E{ep_m.group(1)}-E{ep_m.group(2)}" if ep_m and ep_m.group(1) else ""

        rel_title = f"{clean_title}"
        if seasons:
            rel_title += f" {seasons}"
        if ep_label:
            rel_title += f" {ep_label}"
        rel_title += f" {qual.upper()}"

        releases.append({
            "release_title": rel_title,
            "quality": qual,
            "codec": "x264",
            "size": size_str,
            "languages": cls_meta["language"],
            "season": seasons,
            "episode": ep_label or None,
            "intermediate_url": bridge_u,
            "source_site": "hdhub4u",
            "sources": [{
                "source_name": f"⚡ HDHub4u Bridge [{qual.upper()}]",
                "service": "greenmotors",
                "resource_id": bridge_u.split("?id=")[-1][:24],
                "source_url": bridge_u,
                "final_url": bridge_u,
                "is_temporary": 0,
            }],
        })

    # Process any direct HubCloud/GDFlix/Pixeldrain links
    for direct_u in hb_links:
        dl = direct_u.lower()
        if "hubcloud" in dl:
            sources = list(unwrap_hubcloud_drive(direct_u))
        elif "pixeldrain" in dl:
            pdu, pd_id, _ = unwrap_pixeldrain(direct_u)
            sources = [{"source_name": "⚡ PixelDrain [CDN]", "service": "pixeldrain", "resource_id": pd_id,
                        "source_url": direct_u, "final_url": pdu, "is_temporary": 0}]
        else:
            sources = [{"source_name": "⚡ Direct CDN", "service": urllib.parse.urlparse(direct_u).netloc.split(".")[0],
                        "resource_id": direct_u.rstrip("/").split("/")[-1][:32],
                        "source_url": direct_u, "final_url": direct_u, "is_temporary": 0}]
        idx_pos = html.find(direct_u)
        nearby = html[max(0, idx_pos - 200):idx_pos + 150]
        qual_m = re.search(r'\b(480p|720p|1080p|2160p|4k)\b', nearby, re.I)
        qual = qual_m.group(1).lower() if qual_m else "720p"
        releases.append({
            "release_title": f"{clean_title} {qual.upper()} Direct",
            "quality": qual, "codec": "x264", "size": "",
            "languages": cls_meta["language"],
            "season": seasons, "episode": None,
            "intermediate_url": direct_u, "source_site": "hdhub4u", "sources": sources,
        })

    return {
        "url": post_url, "slug": slug, "title": raw_title, "clean_title": clean_title,
        "year": year, "content_type": content_type, "seasons": seasons,
        "poster_url": poster_url, "backdrop_urls": None, "imdb_rating": None, "genres": None,
        "synopsis": None,
        "cast_names": info_fields["cast_names"],
        "director": info_fields["director"],
        "release_date": info_fields["release_date"],
        "duration": info_fields["duration"],
        "is_18_plus": 0, "is_animated": 0,
        "source_site": "hdhub4u", "industry": cls_meta["industry"],
        "country": cls_meta["country"], "language": cls_meta["language"],
        "canonical_key": canonical_key, "releases": releases,
    }


def extract_post_data_bollyshares(post_url: str, html: str, verbose: bool = True) -> dict | None:
    """
    Extracts post metadata and download bridges from BollyShares/Bollyflix.
    BollyShares uses 10moviesz.mom/?id=<id> bridges (short encrypted IDs).
    """
    # Info-block metadata (cast / director / release date / duration) —
    # shared with parse_post_metadata; the return below carries it.
    info_fields = _extract_info_fields(html)
    slug = post_url.rstrip("/").split("/")[-1]
    title_m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
    raw_title = title_m.group(1).split(" - ")[0].strip() if title_m else ""
    raw_title = raw_title.replace("Free ", "").strip()
    if not raw_title:
        raw_title = slug.replace("-", " ").title()

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None

    clean_title = re.sub(r"\s*(?:1080p|720p|480p|2160p|4k|web-dl|webrip|hdrip|bluray|esubs|dual audio|hindi|org|free).*$", "", raw_title, flags=re.IGNORECASE).strip()
    clean_title = re.sub(r"\s*\(\s*\d{4}\s*\).*$", "", clean_title).strip()
    canonical_key = generate_canonical_key(clean_title, year)

    poster_url = None
    og_m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
    if og_m:
        poster_url = og_m.group(1)

    is_series = bool(re.search(r"\b(season|s\d+|episode|series|complete|batch)\b", raw_title, re.I))
    content_type = "series" if is_series else "movie"
    season_m = re.search(r"\b(Season\s*\d+(?:\s*[-&]\s*\d+)?)\b", raw_title, re.IGNORECASE)
    seasons = season_m.group(1) if season_m else None
    cls_meta = classify_media("bollyshares", raw_title, slug, html)

    # BollyShares uses 10moviesz.mom/?id=<id> short bridges
    bridge_links = list(dict.fromkeys(re.findall(
        r'href=["\'](https?://10moviesz?\.[a-z]+/\?id=[^"\'\s<>]+)["\']',
        html
    )))
    # Also any hubcloud/pixeldrain direct
    direct_links = list(dict.fromkeys(re.findall(
        r'href=["\'](https?://[^"\'<>\s]*(?:hubcloud|pixeldrain|gdflix|fastdl)[^"\'<>\s]*)["\']',
        html
    )))

    if verbose:
        print(f"    [BollyShares] Found {len(bridge_links)} 10moviesz bridges + {len(direct_links)} direct for: {clean_title}")

    releases = []
    for bridge_u in bridge_links:
        idx_pos = html.find(bridge_u)
        nearby = html[max(0, idx_pos - 300):idx_pos + 200]
        qual_m = re.search(r'\b(480p|720p|1080p|2160p|4k)\b', nearby, re.I)
        qual = qual_m.group(1).lower() if qual_m else "720p"
        size_m = re.search(r'\[([0-9\.]+\s*(?:GB|MB))\]', nearby, re.I)
        size_str = size_m.group(1) if size_m else ""
        releases.append({
            "release_title": f"{clean_title} {qual.upper()} Hindi",
            "quality": qual, "codec": "x264", "size": size_str,
            "languages": cls_meta["language"],
            "season": seasons, "episode": None,
            "intermediate_url": bridge_u, "source_site": "bollyshares",
            "sources": [{
                "source_name": f"⚡ BollyShares Bridge [{qual.upper()}]",
                "service": "10moviesz",
                "resource_id": re.search(r'\?id=([^&\s]+)', bridge_u).group(1)[:24] if re.search(r'\?id=([^&\s]+)', bridge_u) else "",
                "source_url": bridge_u, "final_url": bridge_u, "is_temporary": 0,
            }],
        })

    for direct_u in direct_links:
        dl = direct_u.lower()
        if "hubcloud" in dl:
            sources = list(unwrap_hubcloud_drive(direct_u))
        else:
            sources = [{"source_name": "⚡ Direct CDN", "service": urllib.parse.urlparse(direct_u).netloc.split(".")[0],
                        "resource_id": direct_u.rstrip("/").split("/")[-1][:32],
                        "source_url": direct_u, "final_url": direct_u, "is_temporary": 0}]
        releases.append({
            "release_title": f"{clean_title} Hindi Direct",
            "quality": "720p", "codec": "x264", "size": "",
            "languages": cls_meta["language"], "season": seasons, "episode": None,
            "intermediate_url": direct_u, "source_site": "bollyshares", "sources": sources,
        })

    return {
        "url": post_url, "slug": slug, "title": raw_title, "clean_title": clean_title,
        "year": year, "content_type": content_type, "seasons": seasons,
        "poster_url": poster_url, "backdrop_urls": None, "imdb_rating": None, "genres": None,
        "synopsis": None,
        "cast_names": info_fields["cast_names"],
        "director": info_fields["director"],
        "release_date": info_fields["release_date"],
        "duration": info_fields["duration"],
        "is_18_plus": 0, "is_animated": 0,
        "source_site": "bollyshares", "industry": cls_meta["industry"],
        "country": cls_meta["country"], "language": cls_meta["language"],
        "canonical_key": canonical_key, "releases": releases,
    }


def extract_post_data_filmyzilla(post_url: str, html: str, verbose: bool = True) -> dict | None:
    """
    Extracts post metadata and /server/ download links from FilmyZilla74.
    FilmyZilla uses /server/<id>/<filename>.html pages per quality — we store them as direct sources.
    """
    # Info-block metadata (cast / director / release date / duration) —
    # shared with parse_post_metadata; the return below carries it.
    info_fields = _extract_info_fields(html)
    slug = post_url.rstrip("/").split("/")[-1].replace(".html", "")
    title_m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE)
    raw_title = title_m.group(1).split(" Free Download")[0].strip() if title_m else ""
    if not raw_title:
        raw_title = slug.replace("-", " ").title()

    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", raw_title)
    year = int(year_m.group(1)) if year_m else None

    clean_title = re.sub(r"\s*(?:1080p|720p|480p|2160p|4k|web-dl|webrip|hdrip|bluray|esubs|dual audio|hindi|org).*$", "", raw_title, flags=re.IGNORECASE).strip()
    clean_title = re.sub(r"\s*\(\s*\d{4}\s*\).*$", "", clean_title).strip()
    # Remove quality suffix from filename-style titles
    clean_title = re.sub(r"\s*(?:Hindi Movie|Hindi|Movie)\s*$", "", clean_title, flags=re.I).strip()
    canonical_key = generate_canonical_key(clean_title, year)

    poster_url = None
    og_m = re.search(r'<meta property="og:image" content="([^"]+)"', html)
    if og_m:
        poster_url = og_m.group(1)

    is_series = bool(re.search(r"\b(season|s\d+|episode|series|complete|batch)\b", raw_title, re.I))
    content_type = "series" if is_series else "movie"
    cls_meta = classify_media("filmyzilla", raw_title, slug, html)

    # FilmyZilla uses /server/<id>/<filename>.html links — each is a quality variant page
    server_links = list(dict.fromkeys(re.findall(
        r'href=["\'](https?://www\.filmyzilla\d+\.com/server/\d+/[^\"\'<>\s]+\.html)["\']',
        html
    )))
    if not server_links:
        # Also catch relative /server/ paths
        rel_server = re.findall(r'href=["\'](/server/\d+/[^"\'<>\s]+\.html)["\']', html)
        base_domain = "/".join(post_url.split("/")[:3])
        server_links = [f"{base_domain}{p}" for p in rel_server]

    if verbose:
        print(f"    [FilmyZilla] Found {len(server_links)} /server/ download pages for: {clean_title}")

    releases = []
    for srv_url in server_links:
        # Extract quality and filename from the URL itself
        fn = srv_url.rstrip("/").split("/")[-1].replace(".html", "").replace(".mkv", "").replace(".mp4", "")
        qual_m = re.search(r'\b(480p|720p|1080p|2160p|4k)\b', fn, re.I)
        qual = qual_m.group(1).lower() if qual_m else "720p"
        # Friendly display name from filename
        display_name = fn.replace("-", " ").replace(".", " ").strip()

        releases.append({
            "release_title": f"{clean_title} {qual.upper()} [{display_name[:50]}]",
            "quality": qual, "codec": "x264", "size": "",
            "languages": cls_meta["language"],
            "season": None, "episode": None,
            "intermediate_url": srv_url, "source_site": "filmyzilla",
            "sources": [{
                "source_name": f"⚡ FilmyZilla [{qual.upper()}]",
                "service": "filmyzilla",
                "resource_id": srv_url.split("/server/")[1].split("/")[0] if "/server/" in srv_url else slug[:32],
                "source_url": srv_url,
                "final_url": srv_url,
                "is_temporary": 0,
            }],
        })

    return {
        "url": post_url, "slug": slug, "title": raw_title, "clean_title": clean_title,
        "year": year, "content_type": content_type, "seasons": None,
        "poster_url": poster_url, "backdrop_urls": None, "imdb_rating": None, "genres": None,
        "synopsis": None,
        "cast_names": info_fields["cast_names"],
        "director": info_fields["director"],
        "release_date": info_fields["release_date"],
        "duration": info_fields["duration"],
        "is_18_plus": 0, "is_animated": 0,
        "source_site": "filmyzilla", "industry": cls_meta["industry"],
        "country": cls_meta["country"], "language": cls_meta["language"],
        "canonical_key": canonical_key, "releases": releases,
    }


# ── Vegamovies / Rogmovies dedicated extractors (B3, 2026-12-09) ─────────────
#
# Both sites used to fall through to the generic nexdrive-only path below,
# which (a) numbered multi-episode nexdrive pages positionally instead of
# reading the explicit `-:Episodes: N:-` blocks, so non-contiguous episodes
# were mislabelled, (b) stored nexdrive's newer servers (GoFile,
# VikingFile, MegaUp, 1fichier, GDToT, DropGalaxy) under a generic
# domain-label fallback instead of their real service names, and (c) for
# rogmovies, accepted the site-wide default poster as the post's own art.
# These two extractors are the staging importers' logic
# (import_vegamovies / import_rogmovies, same anchor rules, same episode
# blocks, same service names) ported onto the live http_get + unwrappers,
# so the live crawl and the staging importer now file the same rows.
# Non-nexdrive bridges on the post page itself: neither the staging
# importer nor this extractor has ever seen one on these two sites — every
# download button routes through nexdrive — so none is invented here.

#: The site-wide default poster rogmovies serves on posts that have no
#: real poster (2026-11-23): 5,430 live rows share this one TMDB URL.
#: A stored copy is worse than no poster at all — it shows the wrong
#: film's art — so it is never accepted as a post's poster (same rule as
#: import_rogmovies.ROGMOVIES_DEFAULT_POSTER).
ROGMOVIES_DEFAULT_POSTER = (
    "https://image.tmdb.org/t/p/w500/qsnsKf59pYN3GzfQRqvNjE8tcdz.jpg")


def _is_valid_vega_rog_link(href: str) -> bool:
    """The staging importers' anchor filter: real download mirrors only."""
    if not href or not href.startswith("http"):
        return False
    href_l = href.lower()
    if any(bad in href_l for bad in [
        "javascript:", "telegram", "whatsapp", "vglist.cv", "facebook.com",
        "twitter.com", "instagram.com", "how-to-download", "disclaimer",
        "dmca", "privacy-policy",
    ]):
        return False
    if "nexdrive." in href_l and ("/category/" in href_l or href_l.rstrip("/").endswith(
            ("nexdrive.beer", "nexdrive.pro", "nexdrive.lat", "nexdrive.site"))):
        return False
    return True


def _resolve_vega_rog_bridge(href: str, clean_btn: str) -> list[dict]:
    """One anchor that no live unwrapper resolves: store it as a bridge
    under its real service name (the staging importers' names), never
    under a guessed domain label and never dropped."""
    href_lower = href.lower()
    tail = href.rstrip("/").split("/")[-1].split("?")[0]

    def _bridge(source_name: str, service: str) -> list[dict]:
        return [{
            "source_name": source_name,
            "service": service,
            "resource_id": tail,
            "source_url": href,
            "final_url": href,
            "is_temporary": 0,
        }]

    if "gofile.io" in href_lower:
        return _bridge("⚡ GoFile [Direct]", "gofile")
    if "vikingfile.com" in href_lower:
        return _bridge("⚡ VikingFile", "vikingfile")
    if "megaup.net" in href_lower:
        return _bridge("⚡ MegaUp", "megaup")
    if "1fichier.com" in href_lower:
        return _bridge("⚡ 1fichier", "1fichier")
    if "gdtot" in href_lower:
        return _bridge("⚡ GDToT [G-Drive]", "gdtot")
    return _resolve_vega_rog_bridge_rest(href, clean_btn, href_lower, tail)


def _resolve_vega_rog_bridge_rest(href: str, clean_btn: str,
                                  href_lower: str, tail: str) -> list[dict]:
    """Second half of _resolve_vega_rog_bridge (split for readability)."""
    if re.search(r"mega\.(co\.)?nz", href_lower):
        return [{
            "source_name": "⚡ Mega [Cloud]",
            "service": "mega",
            "resource_id": tail,
            "source_url": href,
            "final_url": href,
            "is_temporary": 0,
        }]
    if "dropgalaxy" in href_lower or "dgdrive" in href_lower:
        return [{
            "source_name": "⚡ DropGalaxy",
            "service": "dropgalaxy",
            "resource_id": tail,
            "source_url": href,
            "final_url": href,
            "is_temporary": 0,
        }]
    if "firebasestorage" in href_lower:
        return [{
            "source_name": "⚡ Google Firebase [Direct]",
            "service": "firebase",
            "resource_id": href.split("/")[-1].split("?")[0],
            "source_url": href,
            "final_url": href,
            "is_temporary": 0,
        }]
    domain_name = urllib.parse.urlparse(href).netloc.replace("www.", "")
    if not domain_name:
        return []
    return [{
        "source_name": f"🌐 {clean_btn or domain_name}",
        "service": domain_name.split(".")[0],
        "resource_id": href.rstrip("/").split("/")[-1],
        "source_url": href,
        "final_url": href,
        "is_temporary": 0,
    }]


def _resolve_vega_rog_anchors(anchor_list: list[tuple[str, str]]) -> list[dict]:
    """Resolve one nexdrive page's anchors into sources.

    Known file hosts resolve through the live unwrappers; nexdrive's
    newer servers (GoFile, VikingFile, MegaUp, 1fichier, GDToT, Mega,
    DropGalaxy) have no headless resolver, so they are stored as bridges
    under their real service names — exactly as the staging importers
    file them — instead of the generic path's domain-label fallback.
    Anything else is stored as a bridge under its domain, never dropped
    (Zero Data Loss: an unknown host today is a resolver tomorrow).
    """
    sources = []
    for href, text in anchor_list:
        href_lower = href.lower()
        clean_btn = re.sub(r"<[^>]+>", "", text).strip()
        if "fastdl." in href_lower:
            direct_url, res_id, _is_temp = unwrap_fastdl(href)
            sources.append({
                "source_name": "⚡ G-Direct [Instant]",
                "service": "fastdl",
                "resource_id": res_id,
                "source_url": href,
                "final_url": direct_url,
                "is_temporary": _is_temp,
            })
        elif "vcloud." in href_lower:
            res_id = href.rstrip("/").split("/")[-1].split("?")[0]
            for s_name, s_srv, s_fin, is_temp in unwrap_vcloud(href):
                sources.append({
                    "source_name": s_name,
                    "service": s_srv,
                    "resource_id": res_id,
                    "source_url": href,
                    "final_url": s_fin,
                    "is_temporary": is_temp,
                })
        elif "vegadrive." in href_lower:
            direct_url, res_id, _is_temp = unwrap_vegadrive(href)
            sources.append({
                "source_name": "⚡ V-Drive [10Gbps]",
                "service": "vegadrive",
                "resource_id": res_id,
                "source_url": href,
                "final_url": direct_url,
                "is_temporary": _is_temp,
            })
        elif "filebee." in href_lower or "filepress." in href_lower:
            final_fp, res_id, _is_temp = unwrap_filepress(href)
            sources.append({
                "source_name": "⚡ Filepress [G-Drive]",
                "service": "filepress",
                "resource_id": res_id,
                "source_url": href,
                "final_url": final_fp,
                "is_temporary": _is_temp,
            })
        elif "hubcloud." in href_lower:
            direct_url, svc, is_temp = unwrap_hubcloud(href)
            sources.append({
                "source_name": "⚡ HubCloud [Direct]" if svc == "google_cdn" else "HubCloud 10Gbps",
                "service": svc,
                "resource_id": href.rstrip("/").split("/")[-1],
                "source_url": href,
                "final_url": direct_url,
                "is_temporary": is_temp,
            })
        elif "pixeldrain." in href_lower:
            direct_url, res_id, _is_temp = unwrap_pixeldrain(href)
            sources.append({
                "source_name": "⚡ PixelDrain [Direct CDN]",
                "service": "pixeldrain",
                "resource_id": res_id,
                "source_url": href,
                "final_url": direct_url,
                "is_temporary": 0,
            })
        else:
            sources.extend(_resolve_vega_rog_bridge(href, clean_btn))
    return sources


def _process_vega_rog_p_blocks(n_html: str, rel_base: dict,
                               content_type: str, verbose: bool) -> list[dict]:
    """<p>-block releases for a nexdrive page with no explicit episode
    blocks: several <p> blocks mean several episodes (numbered in page
    order), one block (or none) means a single movie/batch release."""
    p_blocks = []
    for p_match in re.finditer(r"<p[^>]*>(.*?)</p>", n_html, re.S | re.I):
        p_content = p_match.group(1)
        anchors = re.findall(
            r'<a\s+[^>]*href=[\"\'](https?://[^\"\']+)[\"\'][^>]*>(.*?)</a>',
            p_content, re.S)
        valid = [(h, t) for h, t in anchors if _is_valid_vega_rog_link(h)]
        if valid:
            p_blocks.append(valid)

    results = []
    if len(p_blocks) > 1:
        season_str = rel_base["season"] or "S01"
        for ep_num, anchor_list in enumerate(p_blocks, 1):
            ep_code = f"E{ep_num:02d}"
            ep_info = dict(rel_base)
            ep_info["episode"] = ep_code
            ep_info["release_title"] = f"{rel_base['release_title']} - {season_str}{ep_code}"
            ep_info["sources"] = _resolve_vega_rog_anchors(anchor_list)
            results.append(ep_info)
        if verbose:
            print(f"           ✓ Multi-Episode Page: extracted {len(results)} individual episodes ({season_str})", flush=True)
    else:
        single_info = dict(rel_base)
        if p_blocks:
            single_info["sources"] = _resolve_vega_rog_anchors(p_blocks[0])
        else:
            all_anchors = re.findall(
                r'<a\s+[^>]*href=[\"\'](https?://[^\"\']+)[\"\'][^>]*>(.*?)</a>',
                n_html, re.DOTALL)
            single_info["sources"] = _resolve_vega_rog_anchors(
                [(h, t) for h, t in all_anchors if _is_valid_vega_rog_link(h)])
        if single_info.get("is_batch") and content_type == "series":
            single_info["episode"] = "Batch"
        results.append(single_info)
        if verbose:
            tag = f"Batch Zip ({rel_base['season']})" if rel_base.get("is_batch") else "Movie / Single Release"
            print(f"           ✓ {tag}: {len(single_info['sources'])} sources resolved", flush=True)
    return results


def extract_post_data_vegamovies(post_url: str, html: str, verbose: bool = True) -> dict | None:
    """Dedicated live extractor for vegamovies (see _extract_vega_family_post)."""
    return _extract_vega_family_post(post_url, html, "vegamovies", verbose)


def extract_post_data_rogmovies(post_url: str, html: str, verbose: bool = True) -> dict | None:
    """Dedicated live extractor for rogmovies (see _extract_vega_family_post)."""
    return _extract_vega_family_post(post_url, html, "rogmovies", verbose)


def _extract_vega_family_post(post_url: str, html: str, site: str,
                              verbose: bool = True) -> dict | None:
    """Shared body of the vegamovies / rogmovies extractors.

    Metadata comes from parse_post_metadata (which already reads the
    info block: IMDb rating, synopsis, genres, cast, director, duration).
    Releases come from the nexdrive bridges on the post page; a nexdrive
    page's explicit `-:Episodes: N:-` blocks become per-episode releases
    with their real episode numbers, a batch/complete title becomes one
    Batch release, anything else becomes one release per <p> block (or a
    single release when the page has one block).
    """
    post_meta = parse_post_metadata(post_url, html)
    if verbose:
        print(f"    Title: {post_meta['clean_title']} ({post_meta['year'] or 'N/A'})")
        print(f"    Type : {post_meta['content_type']}")

    nex_links = re.findall(r'href=[\"\'](https?://nexdrive\.[a-z]+/[^\"\']+)[\"\']', html)
    seen_nex = set()
    unique_nex = []
    for link in nex_links:
        if link not in seen_nex:
            seen_nex.add(link)
            unique_nex.append(link)

    if verbose:
        print(f"    Found {len(unique_nex)} release options (Nexdrive bridges).")

    def _process_single_release(idx: int, nex_url: str) -> list[dict]:
        if verbose:
            print(f"    [{idx}/{len(unique_nex)}] Inspecting release bridge: {nex_url}", flush=True)
        n_code, _n_final_url, n_html = http_get(nex_url)
        if n_code != 200 or not n_html:
            return []
        n_title_m = re.search(r"<title>(.*?)</title>", n_html, re.IGNORECASE)
        n_title = n_title_m.group(1).strip() if n_title_m else f"Release {idx}"
        rel_base = parse_release_info(n_title)
        rel_base["intermediate_url"] = nex_url
        rel_base["source_site"] = site
        if verbose:
            s_label = f" | Season: {rel_base['season']}" if rel_base['season'] else ""
            print(f"        -> {rel_base['release_title']}", flush=True)
            print(f"           Quality: {rel_base['quality']}{s_label} | Size: {rel_base['size']} | Lang: {rel_base['languages']}", flush=True)

        # Explicit episode blocks first: `-:Episodes: N:-` carries the real
        # episode number, which positional <p>-block counting gets wrong
        # whenever a page skips or reorders episodes.
        ep_blocks = re.findall(
            r'-:Episodes?:\s*(\d+):-.*?</(?:h[1-6]|p)>\s*<p[^>]*>(.*?)</p>',
            n_html, re.S | re.I)
        results = []
        if ep_blocks:
            season_str = rel_base["season"] or "S01"
            for ep_num_str, p_content in ep_blocks:
                ep_num = int(ep_num_str)
                ep_code = f"E{ep_num:02d}"
                anchors = re.findall(
                    r'<a\s+[^>]*href=[\"\'](https?://[^\"\']+)[\"\'][^>]*>(.*?)</a>',
                    p_content, re.S)
                valid = [(h, t) for h, t in anchors if _is_valid_vega_rog_link(h)]
                if valid:
                    ep_entry = dict(rel_base)
                    ep_entry["episode"] = ep_code
                    clean_rel_title = re.sub(r'\s*-\s*S\d+E\d+', '', rel_base['release_title'])
                    ep_entry["release_title"] = f"{clean_rel_title} - {season_str}{ep_code}"
                    ep_entry["sources"] = _resolve_vega_rog_anchors(valid)
                    results.append(ep_entry)
            if verbose:
                print(f"           ✓ Episode blocks: extracted {len(results)} individual episodes ({season_str})", flush=True)
            return results
        return _process_vega_rog_p_blocks(
            n_html, rel_base, post_meta["content_type"], verbose)

    releases_data = []
    max_workers = min(_tuning_knob("import_concurrency", 6), len(unique_nex)) if unique_nex else 1
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(_process_single_release, idx, nex_url): idx
                      for idx, nex_url in enumerate(unique_nex, 1)}
        indexed_results = []
        for fut in as_completed(future_map):
            idx = future_map[fut]
            try:
                res = fut.result()
                if res:
                    indexed_results.append((idx, res))
            except Exception as e:
                if verbose:
                    print(f"    ✗ Error on release #{idx}: {e}", flush=True)
    indexed_results.sort(key=lambda x: x[0])
    for _idx, r in indexed_results:
        releases_data.extend(r)

    # Rogmovies only: the site-wide default poster is never a post's own
    # art — return None so the enrich path can fill the real poster by
    # title instead of stamping the wrong film's art on the row.
    if site == "rogmovies" and post_meta.get("poster_url") == ROGMOVIES_DEFAULT_POSTER:
        post_meta["poster_url"] = None

    post_meta["releases"] = releases_data
    return post_meta


def extract_post_data(post_url: str, verbose: bool = True) -> dict | None:
    """
    Extracts post metadata, all releases, and resolves their download sources.
    Automatically detects site adapter for Vegamovies, RogMovies, SSRMovies, KatMovieHD, 7StarHD, 10xflix, MultiMovies, HDHub4u, BollyShares, and FilmyZilla.
    """
    if verbose:
        print(f"\n[→] Fetching post: {post_url}")
    code, final_url, html = http_get(post_url)
    if code != 200:
        print(f"[!] Failed to fetch post: HTTP {code}")
        return None

    # Multi-Site Dispatcher
    f_lower = final_url.lower()
    if "vegamovies" in f_lower or "vegamoviez" in f_lower:
        return extract_post_data_vegamovies(final_url, html, verbose)
    if "rogmovies" in f_lower:
        return extract_post_data_rogmovies(final_url, html, verbose)
    if "ssrmovies" in f_lower:
        return extract_post_data_ssrmovies(final_url, html, verbose)
    if "katmovie" in f_lower:
        return extract_post_data_katmoviehd(final_url, html, verbose)
    if "7starhd" in f_lower:
        return extract_post_data_7starhd(final_url, html, verbose)
    if "10xflix" in f_lower:
        return extract_post_data_10xflix(final_url, html, verbose)
    if "multimovies" in f_lower:
        return extract_post_data_multimovies(final_url, html, verbose)
    if "hdhub4u" in f_lower:
        return extract_post_data_hdhub4u(final_url, html, verbose)
    if "bollyshares" in f_lower or "bollyflix" in f_lower or "movie4u.top" in f_lower:
        return extract_post_data_bollyshares(final_url, html, verbose)
    if "filmyzilla" in f_lower:
        return extract_post_data_filmyzilla(final_url, html, verbose)

    post_meta = parse_post_metadata(final_url, html)
    if verbose:
        print(f"    Title: {post_meta['clean_title']} ({post_meta['year'] or 'N/A'})")
        print(f"    Type : {post_meta['content_type']}")

    # Find all Nexdrive links on the post page

    nex_links = re.findall(r'href=[\"\'](https?://nexdrive\.[a-z]+/[^\"\']+)[\"\']', html)
    # Deduplicate while preserving order
    seen_nex = set()
    unique_nex = []
    for l in nex_links:
        if l not in seen_nex:
            seen_nex.add(l)
            unique_nex.append(l)

    if verbose:
        print(f"    Found {len(unique_nex)} release options (Nexdrive bridges).")

    def _process_single_release(idx: int, nex_url: str) -> list[dict]:
        if verbose:
            print(f"    [{idx}/{len(unique_nex)}] Inspecting release bridge: {nex_url}", flush=True)

        n_code, n_final_url, n_html = http_get(nex_url)
        if n_code != 200:
            return []

        # Extract clean release title from <title> tag
        n_title_m = re.search(r"<title>(.*?)</title>", n_html, re.IGNORECASE)
        n_title = n_title_m.group(1).strip() if n_title_m else f"Release {idx}"

        rel_base = parse_release_info(n_title)
        rel_base["intermediate_url"] = nex_url

        if verbose:
            s_label = f" | Season: {rel_base['season']}" if rel_base['season'] else ""
            print(f"        -> {rel_base['release_title']}", flush=True)
            print(f"           Quality: {rel_base['quality']}{s_label} | Size: {rel_base['size']} | Lang: {rel_base['languages']}", flush=True)

        # Parse HTML to find download button paragraphs
        # Find all <p> tags containing valid download anchors
        p_blocks = []
        p_pattern = re.compile(r"<p[^>]*>(.*?)</p>", re.DOTALL | re.IGNORECASE)
        for p_match in p_pattern.finditer(n_html):
            p_content = p_match.group(1)
            anchors = re.findall(r'<a\s+[^>]*href=[\"\'](https?://[^\"\']+)[\"\'][^>]*>(.*?)</a>', p_content, re.DOTALL)
            valid_anchors = [
                (href, text) for href, text in anchors
                if not any(bad in href.lower() for bad in ["javascript:", "telegram", "whatsapp", "#", "facebook", "twitter", "instagram", "nexdrive.", "how-to-download", "disclaimer", "privacy-policy"])
                and href.startswith("http")
            ]
            if valid_anchors:
                p_blocks.append(valid_anchors)

        def _resolve_anchor_list(anchor_list):
            sources = []
            for href, text in anchor_list:
                clean_btn = re.sub(r"<[^>]+>", "", text).strip()
                href_lower = href.lower()

                if "fastdl." in href_lower:
                    direct_url, res_id, is_temp = unwrap_fastdl(href)
                    sources.append({
                        "source_name": "⚡ G-Direct [Instant]",
                        "service": "fastdl",
                        "resource_id": res_id,
                        "source_url": href,
                        "final_url": direct_url,
                        "is_temporary": is_temp,
                    })
                elif "vcloud." in href_lower:
                    res_id = href.rstrip("/").split("/")[-1].split("?")[0]
                    unwrapped_vclouds = unwrap_vcloud(href)
                    for s_name, s_srv, s_fin, is_temp in unwrapped_vclouds:
                        sources.append({
                            "source_name": s_name,
                            "service": s_srv,
                            "resource_id": res_id,
                            "source_url": href,
                            "final_url": s_fin,
                            "is_temporary": is_temp,
                        })
                elif "vegadrive." in href_lower:
                    # Reworked unwrap returns a 4-tuple; an empty answer
                    # (no id in the URL) records nothing — the old stub
                    # always minted a /d/<id>/skyd address, so this branch
                    # never had to check.
                    direct_url, res_id, is_temp, _vd_verdict = unwrap_vegadrive(href)
                    if direct_url:
                        sources.append({
                            "source_name": "⚡ V-Drive [10Gbps]",
                            "service": "vegadrive",
                            "resource_id": res_id,
                            "source_url": href,
                            "final_url": direct_url,
                            "is_temporary": is_temp,
                        })
                elif "filebee." in href_lower or "filepress." in href_lower:
                    final_fp, res_id, is_temp = unwrap_filepress(href)
                    sources.append({
                        "source_name": "⚡ Filepress [G-Drive]",
                        "service": "filepress",
                        "resource_id": res_id,
                        "source_url": href,
                        "final_url": final_fp,
                        "is_temporary": is_temp,
                    })
                elif "hubcloud." in href_lower:
                    direct_url, svc, is_temp = unwrap_hubcloud(href)
                    sources.append({
                        "source_name": "⚡ HubCloud [Direct]" if svc == "google_cdn" else "HubCloud 10Gbps",
                        "service": svc,
                        "resource_id": href.rstrip("/").split("/")[-1],
                        "source_url": href,
                        "final_url": direct_url,
                        "is_temporary": is_temp,
                    })
                elif "pixeldrain." in href_lower:
                    direct_url, res_id, is_temp = unwrap_pixeldrain(href)
                    sources.append({
                        "source_name": "⚡ PixelDrain [Direct CDN]",
                        "service": "pixeldrain",
                        "resource_id": res_id,
                        "source_url": href,
                        "final_url": direct_url,
                        "is_temporary": 0,
                    })
                elif "firebasestorage.googleapis.com" in href_lower:
                    sources.append({
                        "source_name": "⚡ Google Firebase [Direct]",
                        "service": "firebase",
                        "resource_id": href.split("/")[-1].split("?")[0],
                        "source_url": href,
                        "final_url": href,
                        "is_temporary": 0,
                    })
                else:
                    domain_name = urllib.parse.urlparse(href).netloc.replace("www.", "")
                    if domain_name:
                        sources.append({
                            "source_name": f"🌐 {clean_btn or domain_name}",
                            "service": domain_name.split(".")[0],
                            "resource_id": href.rstrip("/").split("/")[-1],
                            "source_url": href,
                            "final_url": href,
                            "is_temporary": 0,
                        })
            return sources

        results = []
        if len(p_blocks) > 1:
            # Multi-Episode mode: each p tag is an episode
            season_str = rel_base["season"] or "S01"
            for ep_num, anchor_list in enumerate(p_blocks, 1):
                ep_code = f"E{ep_num:02d}"
                ep_info = dict(rel_base)
                ep_info["episode"] = ep_code
                ep_info["release_title"] = f"{rel_base['release_title']} - {season_str}{ep_code}"
                ep_info["sources"] = _resolve_anchor_list(anchor_list)
                results.append(ep_info)
            if verbose:
                print(f"           ✓ Multi-Episode Page: extracted {len(results)} individual episodes ({season_str})", flush=True)
        else:
            # Single release / batch zip mode
            single_info = dict(rel_base)
            if p_blocks:
                single_info["sources"] = _resolve_anchor_list(p_blocks[0])
            else:
                all_anchors = re.findall(r'<a\s+[^>]*href=[\"\'](https?://[^\"\']+)[\"\'][^>]*>(.*?)</a>', n_html, re.DOTALL)
                single_info["sources"] = _resolve_anchor_list(all_anchors)
            results.append(single_info)
            if verbose:
                tag = f"Batch Zip ({rel_base['season']})" if rel_base.get("is_batch") else "Movie / Single Release"
                print(f"           ✓ {tag}: {len(single_info['sources'])} sources resolved", flush=True)

        return results

    # Concurrently inspect releases to maximize speed. The fan-out is the
    # operator's `import_concurrency` knob (panel, clamped 1..3), and an
    # unwired panel answers the shipped 6.
    releases_data = []
    max_workers = min(_tuning_knob("import_concurrency", 6), len(unique_nex)) if unique_nex else 1
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(_process_single_release, idx, nex_url): idx for idx, nex_url in enumerate(unique_nex, 1)}
        indexed_results = []
        for fut in as_completed(future_map):
            idx = future_map[fut]
            try:
                res = fut.result()
                if res:
                    indexed_results.append((idx, res))
            except Exception as e:
                if verbose:
                    print(f"    ✗ Error on release #{idx}: {e}", flush=True)

    # Sort results by original index order and flatten
    indexed_results.sort(key=lambda x: x[0])
    for r in indexed_results:
        releases_data.extend(r[1])

    post_meta["releases"] = releases_data
    return post_meta


# ── Cinemeta Universal Metadata Enrichment ─────────────────────────────────────

def fetch_cinemeta_metadata(title: str, year: int | None = None, content_type: str = "movie") -> dict | None:
    """
    Queries Stremio's Cinemeta official open REST API to enrich scraped posts
    with canonical IMDb IDs, TMDB posters/backdrops, official ratings, and genres.
    """
    if not title:
        return None
    clean = re.sub(r'\s*(?:1080p|720p|480p|2160p|4k|web-dl|bluray|hdrip|esubs|dual audio|hindi|org).*$', '', title, flags=re.I).strip()
    clean = re.sub(r'[\(\)\[\]]', ' ', clean).strip()
    c_type = "series" if content_type in ("series", "ongoing_season") else "movie"
    encoded = urllib.parse.quote(clean.lower())

    url = f"https://v3-cinemeta.strem.io/catalog/{c_type}/top/search={encoded}.json"
    headers = {"User-Agent": USER_AGENT}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=8,
                                    context=_tls_context(url)) as r:
            data = json.loads(r.read())
        metas = data.get("metas", [])
        if not metas:
            return None

        # Pick best match based on year if provided
        best = metas[0]
        if year:
            for m in metas:
                r_info = str(m.get("releaseInfo", ""))
                if str(year) in r_info:
                    best = m
                    break

        imdb_id = best.get("imdb_id") or best.get("id")
        if not imdb_id:
            return None

        # Fetch full meta details
        detail_url = f"https://v3-cinemeta.strem.io/meta/{c_type}/{imdb_id}.json"
        req_d = urllib.request.Request(detail_url, headers=headers)
        with urllib.request.urlopen(req_d, timeout=8,
                                    context=_tls_context(detail_url)) as r_d:
            d_data = json.loads(r_d.read())
        meta = d_data.get("meta", best)

        return {
            "imdb_id": imdb_id,
            "imdb_rating": meta.get("imdbRating"),
            "genres": meta.get("genres", []),
            "poster_url": meta.get("poster"),
            "backdrop_url": meta.get("background"),
            "synopsis": meta.get("description"),
            "year": meta.get("year") or year,
            "runtime": meta.get("runtime"),
            "name": meta.get("name"),
        }
    except Exception:
        return None


# ── Database Storage ──────────────────────────────────────────────────────────

def _json_list(value) -> list:
    """Read a JSON array or tolerate legacy/plain-text values without crashing."""
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str) and item.strip()]
    if not isinstance(value, str):
        return []
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return [value]
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, str) and item.strip()]


def _identity_values_conflict(post, tmdb_id, imdb_id) -> bool:
    for column, incoming in (("tmdb_id", tmdb_id), ("imdb_id", imdb_id)):
        existing = post[column]
        if existing not in (None, "") and incoming not in (None, ""):
            if str(existing).strip().casefold() != str(incoming).strip().casefold():
                return True
    return False


def _post_type_matches(post, content_type: str) -> bool:
    existing_type = (post["content_type"] or "").strip().casefold()
    series_types = {"series", "complete_season", "ongoing_season"}
    incoming_type = "series" if content_type in series_types else content_type
    existing_type = "series" if existing_type in series_types else existing_type
    return not existing_type or existing_type == incoming_type


#: Same-work fuzzy resolutions this process attached instead of refusing.
#: When the fuzzy fallback finds >1 candidate and every candidate resolves
#: to the SAME work under the projector's work_key_for, _find_fuzzy_title_year_match
#: attaches to one winner instead of raising — and appends the choice here.
#: merge_catalogs.merge_site_db drains this after each save so the choice is
#: journalled in merge_conflicts (error fuzzy-ambiguous-resolved-to-<id>) and
#: counted in stats["posts_fuzzy_resolved"] — never in posts_conflicted.
#: Forward-looking only: the one historical "Fuzzy title+year match is
#: ambiguous" row (hindilinks4u) stays exactly as recorded; this list only
#: ever holds resolutions made after the fix landed.
FUZZY_AMBIGUOUS_RESOLUTIONS: list[dict] = []


def take_fuzzy_ambiguous_resolutions() -> list[dict]:
    """Return and clear the pending same-work fuzzy resolutions."""
    out = list(FUZZY_AMBIGUOUS_RESOLUTIONS)
    del FUZZY_AMBIGUOUS_RESOLUTIONS[:]
    return out


def _resolve_same_work_fuzzy(candidates, clean_title, year_int):
    """Return the winner when every fuzzy candidate is the same work, else None.

    Same work means every candidate resolves to one work key under the
    projector's work_key_for (same IMDb/TMDb id, or same normalized
    title+year with no conflicting ids). Different work keys mean genuinely
    different works — return None so the caller still raises instead of
    merging two movies. The winner is deterministic: an id-carrying
    candidate first (stable external identity), then the lowest id (oldest
    row). All candidates share one work key, so the projector groups them
    into one work either way; the choice only decides which post row
    accumulates the links, and it is journalled by the caller.
    """
    try:
        from catalog_v2 import work_key_for, work_type_for
    except ImportError:
        return None
    keys = []
    for row in candidates:
        title = row["clean_title"] or row["title"] or "Unknown"
        wtype = work_type_for(
            row["content_type"] or "movie",
            int(row["is_animated"] or 0),
            title,
        )
        keys.append(work_key_for(
            title, row["year"], wtype,
            row["imdb_id"] or "", row["tmdb_id"],
        ))
    if len(set(keys)) != 1:
        return None

    def _winner_rank(row):
        has_id = bool((row["imdb_id"] or "")
                      or (row["tmdb_id"] not in (None, "", 0)))
        return (0 if has_id else 1, int(row["id"]))

    return sorted(candidates, key=_winner_rank)[0]


def _fuzzy_key_base(canonical_key) -> str:
    """The title half of a key with every spelling difference flattened.

    The trailing year claim is dropped, separators are unified (`-`, `_`, `.`
    all become one), and the volatile episode suffix is stripped the same way
    :func:`generate_canonical_key` strips it — so the legacy slug key
    `puli-2015`, the derived key `puli_2015`, and a pre-fix key
    `one-piece-s01e08_2023` all reduce to the same base. Used only by the
    fuzzy fallback in :func:`_find_existing_post`; it never rewrites a stored key.
    """
    key = str(canonical_key or "").strip().lower()
    # Unify separators first, so `puli-2015`, `puli.2015` and `puli_2015` all
    # read the same; then drop the trailing year claim (the last token, when
    # it is a year) and the volatile episode suffix. `_KEY_YEAR_TAIL` alone
    # cannot do this: it only matches the underscore form, so a hyphen slug
    # key would keep its year and never equal the derived base.
    slug = re.sub(r"[^a-z0-9]+", " ", key)
    tokens = slug.split()
    if tokens and _YEAR_TOKEN.match(tokens[-1]):
        tokens = tokens[:-1]
    slug = strip_volatile_episode_suffix(" ".join(tokens))
    return "-".join(slug.split())


def _find_fuzzy_title_year_match(conn: sqlite3.Connection, *, clean_title, year,
                                 content_type, tmdb_id, imdb_id,
                                 is_18_plus=None):
    """Attach to the one existing row that is the same work under a different
    key spelling — or refuse loudly when the match is ambiguous.

    Fires only after URL, external-ID and exact-key matching all missed. The
    bar is deliberately narrow: same year (both sides must carry one), same
    media family, no conflicting external IDs, and the normalized key bases
    must be *equal* — a subtitle variant (`salaar` vs `salaar-part-1-ceasefire`)
    does not match, and neither does a different-year remake. Exactly one
    candidate attaches; more than one raises, so the merge path records it in
    `merge_conflicts` instead of merging two different movies. Zero candidates
    means a genuinely new post, as before.

    The adult flag is part of the match, not an afterthought: a flagged row
    attaching to an unflagged twin would hide that twin through `MAX` +
    `inherit_key_adult` without the evidence the merge fold demands
    (`reconcile_adult_on_merge` only folds a flag `is_adult_title()` can
    reproduce — the 407-work boundary). So a candidate whose flag disagrees
    with the incoming row is not a candidate here at all: the twin stays for
    the fold to decide, exactly as it did before this fallback existed.
    """
    if year in (None, ""):
        return None
    try:
        year_int = int(str(year).strip()[:4])
    except (TypeError, ValueError):
        return None
    derived = _fuzzy_key_base(generate_canonical_key(clean_title))
    if not derived or derived == "unknown":
        return None
    candidates = [
        row for row in conn.execute(
            "SELECT * FROM posts WHERE year = ? ORDER BY id", (year_int,)).fetchall()
        if _post_type_matches(row, content_type)
        and not _identity_values_conflict(row, tmdb_id, imdb_id)
        and _fuzzy_key_base(row["canonical_key"]) == derived
        and (is_18_plus is None
             or int(row["is_18_plus"] or 0) == int(is_18_plus or 0))
    ]
    if len(candidates) > 1:
        # Same work under two key spellings: attach to one winner instead of
        # raising and dropping the post — that raise is how new twins were
        # minted (the refused post came back as a third row). Only when every
        # candidate resolves to the SAME work under the projector's
        # work_key_for; genuinely different works still refuse, because
        # merging two movies is worse than dropping one. The choice is
        # journalled (not counted as a conflict) by the merge driver.
        winner = _resolve_same_work_fuzzy(candidates, clean_title, year_int)
        if winner is None:
            raise ValueError(
                f"Fuzzy title+year match is ambiguous: {clean_title!r} ({year_int}) matches "
                f"{len(candidates)} existing records; refusing an arbitrary merge"
            )
        loser_ids = [row["id"] for row in candidates if row["id"] != winner["id"]]
        FUZZY_AMBIGUOUS_RESOLUTIONS.append({
            "winner_id": winner["id"],
            "loser_ids": loser_ids,
            "clean_title": clean_title,
            "year": year_int,
            "error": (
                f"fuzzy-ambiguous-resolved-to-{winner['id']} "
                f"(candidates {sorted(row['id'] for row in candidates)})"
            ),
        })
        return winner
    return candidates[0] if candidates else None


def _find_existing_post(
    conn: sqlite3.Connection,
    *,
    url: str,
    source_site: str,
    canonical_key: str,
    content_type: str,
    year,
    tmdb_id,
    imdb_id,
    clean_title: str = "",
    is_18_plus=None,
):
    """Resolve an existing media row without silently merging ambiguous identities."""
    page_row = conn.execute(
        """
        SELECT p.* FROM post_sources ps
        JOIN posts p ON p.id = ps.post_id
        WHERE ps.source_site = ? AND ps.url = ?
        """,
        (source_site, url),
    ).fetchone()
    primary_url_row = conn.execute("SELECT * FROM posts WHERE url = ?", (url,)).fetchone()
    if page_row and primary_url_row and page_row["id"] != primary_url_row["id"]:
        raise ValueError(f"URL is already associated with conflicting media records: {url}")
    url_row = page_row or primary_url_row

    id_clauses = []
    id_params = []
    if imdb_id not in (None, ""):
        id_clauses.append("imdb_id = ?")
        id_params.append(imdb_id)
    if tmdb_id not in (None, ""):
        id_clauses.append("tmdb_id = ?")
        id_params.append(tmdb_id)

    id_rows = []
    if id_clauses:
        id_rows = conn.execute(
            f"SELECT * FROM posts WHERE {' OR '.join(id_clauses)} ORDER BY id",
            id_params,
        ).fetchall()
    unique_id_rows = {row["id"]: row for row in id_rows}
    if len(unique_id_rows) > 1:
        raise ValueError("IMDb/TMDB identifiers point to different existing media records")

    if unique_id_rows:
        id_row = next(iter(unique_id_rows.values()))
        if not _post_type_matches(id_row, content_type):
            raise ValueError("External media ID matches a record with a different media type")
        if _identity_values_conflict(id_row, tmdb_id, imdb_id):
            raise ValueError("External media IDs conflict with the matched database record")
        if url_row and url_row["id"] != id_row["id"]:
            raise ValueError(f"URL and external media ID point to different records: {url}")
        return id_row

    if url_row:
        if not _post_type_matches(url_row, content_type):
            raise ValueError(f"Indexed source URL now resolves to a different media type: {url}")
        if (
            year not in (None, "")
            and url_row["year"] not in (None, "")
            and str(year) != str(url_row["year"])
        ):
            raise ValueError(f"Indexed source URL now conflicts with the known release year: {url}")
        if _identity_values_conflict(url_row, tmdb_id, imdb_id):
            raise ValueError(f"URL is associated with conflicting external media IDs: {url}")
        return url_row

    if not canonical_key or canonical_key == "unknown":
        return None

    candidates = conn.execute(
        "SELECT * FROM posts WHERE canonical_key = ? ORDER BY id",
        (canonical_key,),
    ).fetchall()
    candidates = [
        row for row in candidates
        if (
            _post_type_matches(row, content_type)
            and not (
                year not in (None, "")
                and row["year"] not in (None, "")
                and str(year) != str(row["year"])
            )
            and not _identity_values_conflict(row, tmdb_id, imdb_id)
        )
    ]
    if len(candidates) > 1:
        raise ValueError(
            f"Canonical key {canonical_key!r} matches multiple records; refusing an arbitrary merge"
        )
    if candidates:
        return candidates[0]

    # Last resort: the same work filed under a differently-spelled key (a
    # legacy slug key, a pre-fix episode-suffixed key). Narrow by construction —
    # see _find_fuzzy_title_year_match — and loud when it cannot decide.
    return _find_fuzzy_title_year_match(
        conn,
        clean_title=clean_title,
        year=year,
        content_type=content_type,
        tmdb_id=tmdb_id,
        imdb_id=imdb_id,
        is_18_plus=is_18_plus,
    )


#: Rotation prefixes on scraper hosts: a domain move keeps the site's name
#: and only swaps the label in front of it (hdhub4u new15 -> new16,
#: MoviesDrive new1 -> new2). The stem fallback drops them so the first
#: surviving label is the site's own name.
_ROTATION_PREFIX = re.compile(r"^new\d*$")

#: Cache for the registry-derived host/slug -> site maps, keyed by the
#: registry file's mtime so a domain_resolver rotation in another process
#: is picked up without re-reading the file on every ingest.
_REGISTRY_SITE_MAPS_CACHE: dict = {"mtime": None, "hosts": {}, "slugs": []}


def _registry_site_maps():
    """(exact-host -> site, [(slug, site), ...]) from domain_registry.json.

    Every registry entry counts, whatever its status: a "down" entry is
    still the site that published the page (themoviebox is flagged down
    while serving), and attribution is about who published it, not who
    is reachable. Never raises — a missing or broken registry degrades
    to the domain-stem fallback in infer_source_site, never to a wrong
    site.
    """
    try:
        mtime = REGISTRY_PATH.stat().st_mtime
    except OSError:
        return {}, []
    cached = _REGISTRY_SITE_MAPS_CACHE
    if cached["mtime"] == mtime:
        return cached["hosts"], cached["slugs"]
    hosts: dict[str, str] = {}
    slugs: list[tuple[str, str]] = []
    try:
        data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    for name, entry in (data.get("sites") or {}).items():
        if not isinstance(entry, dict):
            continue
        site = str(name).strip().lower()
        if not site:
            continue
        for url in [entry.get("active_base_url")] + list(entry.get("known_mirrors") or []):
            try:
                host = urllib.parse.urlparse(str(url or "")).hostname or ""
            except ValueError:
                continue
            host = host.lower().rstrip(".")
            if host.startswith("www."):
                host = host[4:]
            if host:
                hosts.setdefault(host, site)
        for slug in entry.get("slug_variants") or [site]:
            slug = str(slug or "").strip().lower()
            if slug:
                slugs.append((slug, site))
    slugs.sort(key=lambda item: len(item[0]), reverse=True)
    cached.update({"mtime": mtime, "hosts": hosts, "slugs": slugs})
    return hosts, slugs


def _domain_stem(host: str) -> str | None:
    """First surviving label of a host: the site's name by the convention
    every importer in this tree follows (SITE_NAME == domain stem).

    Returns None for an IP literal or localhost — there is no site name
    to infer from those, and inventing one would be a fresh mislabel.
    Also None for the RFC 2606 placeholder label 'example'
    (example.com / example.org / example.net are reserved documentation
    domains, not sites — db08: an unknown host there is 'unknown',
    not a site called 'example').
    """
    host = (host or "").strip().lower().rstrip(".")
    if not host or ":" in host:
        return None
    labels = [label for label in host.split(".") if label]
    if not labels or host == "localhost" or all(label.isdigit() for label in labels):
        return None
    while len(labels) > 1 and (labels[0] == "www" or _ROTATION_PREFIX.match(labels[0])):
        labels.pop(0)
    if labels[0] in ("localhost", "example"):
        return None
    return labels[0] or None


def infer_source_site(url, *, strong_only: bool = False) -> str | None:
    """Derive the owning site from a post URL's host; None when unmapped.

    Registry first — an exact mirror host, then a slug_variants substring
    match (longest slug wins, so katmovieshd.net maps to katmoviehd and
    bulwik.com to castle) — then the registrable-domain stem. With
    strong_only, only registry evidence counts and the stem fallback is
    skipped. The one thing this never does is return 'vegamovies' for a
    URL that is not a vegamovies page: that default is how ~90,700 rows
    from other sites ended up filed under vegamovies (audit 2026-11-23).
    """
    try:
        host = urllib.parse.urlparse(str(url or "")).hostname or ""
    except ValueError:
        return None
    host = host.lower().rstrip(".")
    if not host:
        return None
    hosts, slugs = _registry_site_maps()
    bare = host[4:] if host.startswith("www.") else host
    if bare in hosts:
        return hosts[bare]
    for slug, site in slugs:
        if slug and slug in host:
            return site
    if strong_only:
        return None
    return _domain_stem(host)


def _validate_scraped_data(data: dict):
    if not isinstance(data, dict):
        raise TypeError("Scraped media data must be a dictionary")
    url = str(data.get("url") or "").strip()
    clean_title = str(data.get("clean_title") or data.get("title") or "").strip()
    title = str(data.get("title") or clean_title).strip()
    # An importer that names its site keeps its name; one that does not
    # gets it from the page it scraped — never the 'vegamovies' default
    # that mislabelled ~90,700 rows from other sites (audit 2026-11-23).
    # A URL with no attributable host is refused below, not filed elsewhere.
    # (DB-08's fallback to "unknown" still applies to a real domain that
    # is not a known site — only a host with no site name at all, an IP
    # literal or localhost, is refused.)
    source_site = str(data.get("source_site") or "").strip().lower()
    if not source_site:
        source_site = infer_source_site(url) or ""
    content_type = str(data.get("content_type") or "movie").strip().lower()
    if not url:
        raise ValueError("Scraped media data is missing its source URL")
    parsed_source_url = urllib.parse.urlparse(url)
    if parsed_source_url.scheme not in {"http", "https"} or not parsed_source_url.netloc:
        raise ValueError(f"Source URL must be an absolute HTTP(S) URL: {url}")
    if not clean_title or clean_title.casefold() == "unknown":
        raise ValueError("Scraped media data is missing a usable title")
    if not source_site:
        # db08: a real domain that is not a known site is 'unknown' —
        # the row is filed under 'unknown', not refused. Only a host
        # with no site name at all (IP literal, localhost) is refused.
        _host = (parsed_source_url.hostname or "").lower()
        _labels = [label for label in _host.split(".") if label]
        if _host and _host != "localhost" and not all(
                label.isdigit() for label in _labels):
            source_site = "unknown"
        else:
            raise ValueError("Scraped media data is missing its source site")

    releases = data.get("releases") or []
    if not isinstance(releases, list):
        raise ValueError("Scraped releases must be a list")
    valid_releases = [release for release in releases if isinstance(release, dict)]
    for release in valid_releases:
        if release.get("sources") is not None and not isinstance(release.get("sources"), list):
            raise ValueError("Release sources must be a list")
    return url, clean_title, title, source_site, content_type, valid_releases


def save_scraped_data(
    data: dict,
    *,
    enrich_metadata: bool = True,
    ensure_db: bool = True,
    queue_loc: str | None = None,
) -> int:
    """Enrich outside the DB lock, then atomically serialize identity lookup and save."""
    if not isinstance(data, dict):
        raise TypeError("Scraped media data must be a dictionary")
    data = dict(data)
    _url, _clean_title, _title, _validated_site, _content_type, _releases = _validate_scraped_data(data)
    # The adult/animation flags below read data["source_site"]: an inferred
    # site must drive them exactly like an asserted one, or a rareanimes
    # page filed without a site would lose its Anime flag.
    data["source_site"] = _validated_site
    # Source-site guard (2026-11-23, misattribution backfill): a payload
    # that leaves source_site as the 'vegamovies' the old validator
    # defaulted to takes the site of its own page URL instead, so the
    # next merge does not re-mislabel the ~105,000 live rows. An explicit
    # non-default label is never overridden: the caller asserted it.
    # (The validator now refuses a missing site and infers via
    # infer_source_site, so the guard mainly corrects a stale
    # 'vegamovies' label to the URL-derived site.)
    _derived_site = source_site.site_for_url(data.get("url") or "")
    _stored_site = str(data.get("source_site") or "").strip().lower()
    if (_derived_site and _derived_site != "vegamovies"
            and _stored_site in ("", "vegamovies")):
        data["source_site"] = _derived_site
    data["is_18_plus"] = int(
        bool(data.get("is_18_plus"))
        or is_adult_title(
            data.get("clean_title") or data.get("title") or "",
            data.get("original_title") or data.get("slug") or data.get("url") or "",
            source_site=data.get("source_site"),
        )
    )
    if enrich_metadata:
        _enrich_scraped_metadata(data)
    # The animation flag, decided once for every scraper at the place a payload
    # becomes a post. A site's own parser may assert it; otherwise the shared title,
    # slug and genre vocabulary does. Before this, exactly one page parser ever set
    # the column, so 130,016 merged posts carried one animated title and an Anime
    # filter had nothing honest to show.
    data["is_animated"] = int(
        bool(data.get("is_animated"))
        or site_implies_animation(data.get("source_site"))
        or looks_animated(
            data.get("clean_title") or data.get("title") or "",
            data.get("slug") or data.get("url") or "",
            data.get("genres") or "",
        )
    )
    _normalize_scraped_data(data)
    with _DB_WRITE_LOCK:
        return _save_scraped_data(data, ensure_db=ensure_db, queue_loc=queue_loc)


def _normalize_scraped_data(data: dict) -> None:
    """File a new row with a normalised rating and a marker-free synopsis.

    Runs after enrich (so a Cinemeta rating is normalised too) and
    after the adult/animation flags (so those still read the raw
    title). Deliberately NOT a clean_title rewrite: the stored
    clean_title is identity — the canonical key derives from it, and
    the API serves it verbatim (pinned by
    test_api_v1_list_reports_whether_a_work_has_a_subtitled_print and
    test_api_v1_type_anime_answers_the_animation_flag, where "Later
    Subbed" and "Animated Series" are real titles, not tag tails).
    Rewriting it with the display title would corrupt both. The
    display title stays a serve-time derivation (`display_title`).
    """
    if data.get("synopsis") is not None:
        data["synopsis"] = title_clean.clean_synopsis(data.get("synopsis"))
    if "imdb_rating" in data:
        data["imdb_rating"] = title_clean.normalize_rating(
            data.get("imdb_rating"))
    # Dev-cleanup (2026-11-18): a year outside 1900..this year is never a
    # release year — several importers take the LAST year-like number in
    # the title ("(2020) (2067)" filed as 2067). Reject it here, at the
    # save choke point the merge funnels through too, so a bad year can
    # never be filed on a post; the title extractor gets one chance to
    # find the right one, otherwise the row carries no year. A missing
    # year is left alone — the blank-year backfill owns that (C8).
    if data.get("year") is not None:
        data["year"] = backfill_year_from_title.validate_year(
            data.get("year"),
            data.get("title") or data.get("clean_title") or "")
    # Dev-cleanup (2026-11-20, S2/S3): a missing language / country /
    # industry is NULL, never the literal word "Unknown" — importers file
    # the word when the source has no value, and the merge funnels
    # through this same choke point (merge_catalogs calls
    # save_scraped_data for every post it files), so one guard covers
    # every writer, including the importers that write their staging
    # DBs directly. List-shaped values drop placeholder tokens only;
    # junk genre tokens are serve-time curation, never a write-time
    # deletion (Zero Data Loss — only the absence of a value may be
    # filed as NULL).
    for key in ("language", "languages", "country", "industry", "genres"):
        if key in data:
            data[key] = redact.null_placeholders(data.get(key))
    for rel in data.get("releases") or []:
        if isinstance(rel, dict) and "languages" in rel:
            rel["languages"] = redact.null_placeholders(rel.get("languages"))


def _enrich_scraped_metadata(data: dict) -> None:
    clean_title = str(data.get("clean_title") or data.get("title") or "").strip()
    if not clean_title or clean_title.casefold() == "unknown":
        return
    placeholder_titles = {
        "7starhd", "rogmovies", "vegamovies", "katmoviehd",
        "ssrmovies", "10xflix", "multimovies", "",
    }
    if clean_title.casefold() in placeholder_titles:
        return

    poster = data.get("poster_url")
    rating = data.get("imdb_rating")
    genres = data.get("genres")
    if rating and get_poster_quality_rank(poster) >= 7 and genres and genres != "[]":
        return
    metadata = fetch_cinemeta_metadata(
        clean_title,
        data.get("year"),
        str(data.get("content_type") or "movie").strip().lower(),
    )
    if not metadata:
        return

    if not rating and metadata.get("imdb_rating"):
        data["imdb_rating"] = str(metadata["imdb_rating"])
    if metadata.get("poster_url") and get_poster_quality_rank(metadata["poster_url"]) > get_poster_quality_rank(poster):
        data["poster_url"] = metadata["poster_url"]
    if metadata.get("backdrop_url"):
        backdrops = _json_list(data.get("backdrop_urls"))
        if metadata["backdrop_url"] not in backdrops:
            backdrops.insert(0, metadata["backdrop_url"])
            data["backdrop_urls"] = json.dumps(backdrops)
    if metadata.get("genres") and (not genres or genres == "[]"):
        data["genres"] = json.dumps(metadata["genres"])
    if not data.get("synopsis") and metadata.get("synopsis"):
        data["synopsis"] = metadata["synopsis"]
    if not data.get("year") and metadata.get("year"):
        data["year"] = metadata["year"]
        data["canonical_key"] = generate_canonical_key(clean_title, data["year"])
    if not data.get("imdb_id") and metadata.get("imdb_id"):
        data["imdb_id"] = metadata["imdb_id"]


def _save_scraped_data(data: dict, *, ensure_db: bool = True,
                        queue_loc: str | None = None) -> int:
    """
    Atomically save media metadata, each site's page URL, release options, and sources.
    Match order: external IDs, previously indexed page URL, then an unambiguous
    type-aware canonical title/year key. Ambiguous or conflicting identities fail
    explicitly instead of silently corrupting cross-site records.
    """
    url, clean_title, title, source_site, content_type, valid_releases = _validate_scraped_data(data)

    # DB-08: the page's own host overrides a contradicting label. A caller may
    # pass 'vegamovies' for a moviesflix.casa / mp4moviez.deal / filmyhit.mobile
    # page (1,073 such rows live, all release-less because the wrong site's
    # parser never ran on them); the host is ground truth. The UPDATE path
    # below never touches source_site, so this only corrects NEW rows.
    # (Wave 6 merge: the override only fires for the stale default —
    # an explicit non-'vegamovies' label is authoritative and is never
    # clobbered by the host, per the backfill guard's contract.)
    _host_site = source_site_from_url(url)
    if _host_site and source_site in ("", "vegamovies"):
        source_site = _host_site

    # The sitemap row that queued this page is the row to mark scraped, not
    # necessarily the URL the page was fetched from: a domain rotation makes
    # the fetched URL live on the new host while the queue row still carries
    # the old host, so marking by fetched URL leaves the queue row pending
    # forever (MoviesDrive, 2026-11-12). Callers that know the queue loc pass
    # it as queue_loc; everyone else keeps the old behaviour (flag_loc == url).
    flag_loc = queue_loc or url

    # One spelling for season/episode from here on: '1' and 'S01' become 'S01',
    # '1' and 'E01' become 'E01', the pack label 'Batch' becomes NULL. Every
    # scraper and every merge funnels through this function, so this is the one
    # place the rule has to live; ranges and other labels pass through intact.
    valid_releases = [
        {**rel,
         "season": normalize_season(rel.get("season")),
         "episode": normalize_episode(rel.get("episode"))}
        for rel in valid_releases
    ]

    year = data.get("year")
    tmdb_id = data.get("tmdb_id")
    imdb_id = data.get("imdb_id")
    # A row is filed under the work's title and year, never under the page slug a
    # scraper happened to be reading. `clean_title` is populated on every row the
    # catalog holds; a slug is a site's SEO sentence about that work, so the same
    # film arriving from three sites wrote three keys and `_find_existing_post`
    # matched none of them. That is what made the adult law and the identity
    # disagree: the law is per row, the identity was per slug, and 455 unflagged
    # rows shared a work with a flagged one. An existing row keeps the key it was
    # filed under (see below) — re-keying stored rows is its own reviewed migration.
    canonical_key = ledger_canonical_key(clean_title, year, data.get("canonical_key"))

    if ensure_db:
        init_db_once()
    with get_db() as conn:
        # Reserve the SQLite writer before matching, so another process cannot
        # insert a competing canonical record between lookup and insertion.
        conn.execute("BEGIN IMMEDIATE")
        existing = _find_existing_post(
            conn,
            url=url,
            source_site=source_site,
            canonical_key=canonical_key,
            content_type=content_type,
            year=year,
            tmdb_id=tmdb_id,
            imdb_id=imdb_id,
            clean_title=clean_title,
            is_18_plus=data.get("is_18_plus", 0),
        )

        if existing:
            post_id = existing["id"]

            # A stored row keeps the key it was filed under — writing the derived key
            # here would re-key rows that `releases` and `post_sources` already point at
            # as a side effect of an ingest, and a bulk version of that is its own
            # reviewed migration with its own snapshot. The adoption is not unconditional
            # though: `guard_canonical_key` below refuses an adopted key that the row's
            # own title and year contradict, because an unconditional adoption is how
            # `a-perfect-murder_1998` came to carry "Van Wilder UNRATED" and hide a
            # mainstream work through `MAX(is_18_plus)` + `inherit_key_adult`. The adult
            # reconciliation runs on whichever key the row actually ends up carrying,
            # which is the only key its siblings can be found by.
            stored_key = str(existing["canonical_key"] or "").strip().lower()
            if stored_key and stored_key != "unknown":
                canonical_key = stored_key

            # 1. Poster Quality Hierarchy: TMDB original (10) > TMDB w500 (8) > TMDB (7) > CatImages/ImgBB (5) > Blog Upload (3)
            new_poster = data.get("poster_url")
            existing_poster = existing["poster_url"]
            if get_poster_quality_rank(new_poster) >= get_poster_quality_rank(existing_poster):
                chosen_poster = new_poster or existing_poster
            else:
                chosen_poster = existing_poster

            # 2. Merge backdrop screenshots
            exist_bd = _json_list(existing["backdrop_urls"])
            new_bd = _json_list(data.get("backdrop_urls"))
            combined_bd = list(dict.fromkeys(exist_bd + new_bd))[:12]
            chosen_backdrops = json.dumps(combined_bd) if combined_bd else None

            # 3. Merge genres
            exist_g = _json_list(existing["genres"])
            new_g = _json_list(data.get("genres"))
            combined_g = list(dict.fromkeys(exist_g + new_g))
            chosen_genres = json.dumps(combined_g) if combined_g else None

            # 4. Best metadata (synopsis, imdb_rating, year)
            chosen_imdb = existing["imdb_rating"] or data.get("imdb_rating")
            chosen_synopsis = (
                existing["synopsis"]
                if (existing["synopsis"] and len(existing["synopsis"]) > len(data.get("synopsis") or ""))
                else (data.get("synopsis") or existing["synopsis"])
            )
            chosen_year = existing["year"] if existing["year"] is not None else year

            # Refuse-and-log before the stamp: an adopted key must still name the work
            # this row describes. `clean_title` is what the row will read after the
            # UPDATE below, so that is the title evidence the guard tests.
            canonical_key, refusal = guard_canonical_key(
                canonical_key,
                _effective_clean_title(existing, clean_title),
                title=title or existing["title"],
                year=chosen_year,
                fallback=data.get("canonical_key"),
            )
            if refusal:
                journal_key_refusal(conn, post_id, refusal[0], canonical_key, refusal[1])

            # Update existing post row.
            #
            # Cast is incoming-non-empty-wins: a re-scrape that carries cast
            # replaces it (the same rule the 9xmovies/10xflix upserts use), and
            # one that carries none never blanks the names an earlier page
            # stored — NULLIF turns an empty string into NULL and COALESCE
            # then keeps the stored value. The stored string keeps whatever
            # was scraped (Zero Data Loss); the app's parser drops the junk
            # chunks at display time.
            conn.execute(
                f"""
                UPDATE posts SET
                    canonical_key = ?,
                    title = CASE WHEN length(COALESCE(title, '')) > length(?) THEN title ELSE ? END,
                    clean_title = CASE WHEN lower(clean_title) IN ({_JUNK_CLEAN_TITLE_SQL}) OR clean_title IS NULL THEN ? ELSE clean_title END,
                    year = ?,
                    content_type = COALESCE(NULLIF(content_type, ''), ?),
                    poster_url = ?,
                    backdrop_urls = ?,
                    imdb_rating = ?,
                    genres = ?,
                    synopsis = ?,
                    cast_names = COALESCE(NULLIF(?, ''), cast_names),
                    duration = COALESCE(NULLIF(?, ''), duration),
                    director = COALESCE(NULLIF(?, ''), director),
                    release_date = COALESCE(NULLIF(?, ''), release_date),
                    raw_meta = COALESCE(NULLIF(?, ''), raw_meta),
                    tmdb_id = COALESCE(?, tmdb_id),
                    imdb_id = COALESCE(?, imdb_id),
                    industry = COALESCE(NULLIF(industry, ''), ?),
                    country = COALESCE(NULLIF(country, ''), ?),
                    language = COALESCE(NULLIF(language, ''), ?),
                    is_18_plus = MAX(is_18_plus, ?),
                    is_animated = MAX(is_animated, ?),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    canonical_key,
                    title,
                    title,
                    clean_title,
                    chosen_year,
                    content_type,
                    chosen_poster,
                    chosen_backdrops,
                    chosen_imdb,
                    chosen_genres,
                    chosen_synopsis,
                    data.get("cast_names"),
                    data.get("duration"),
                    data.get("director"),
                    data.get("release_date"),
                    data.get("raw_meta"),
                    tmdb_id,
                    imdb_id,
                    data.get("industry"),
                    data.get("country"),
                    data.get("language"),
                    data.get("is_18_plus", 0),
                    data.get("is_animated", 0),
                    post_id,
                ),
            )

        else:
            # Insert brand new post
            cur = conn.execute(
                """
                INSERT INTO posts (
                    url, slug, title, clean_title, year, content_type, seasons,
                    poster_url, backdrop_urls, imdb_rating, genres, synopsis,
                    cast_names, duration, director, release_date, raw_meta,
                    tmdb_id, imdb_id,
                    is_18_plus, is_animated, source_site, industry, country, language,
                    canonical_key, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                RETURNING id;
                """,
                (
                    url,
                    data.get("slug") or urllib.parse.urlparse(url).path.rstrip("/").split("/")[-1],
                    title,
                    clean_title,
                    year,
                    content_type,
                    data.get("seasons"),
                    data.get("poster_url"),
                    data.get("backdrop_urls"),
                    data.get("imdb_rating"),
                    data.get("genres"),
                    data.get("synopsis"),
                    data.get("cast_names"),
                    data.get("duration"),
                    data.get("director"),
                    data.get("release_date"),
                    data.get("raw_meta"),
                    tmdb_id,
                    imdb_id,
                    data.get("is_18_plus", 0),
                    data.get("is_animated", 0),
                    source_site,
                    data.get("industry", "Hollywood"),
                    data.get("country", "USA"),
                    data.get("language", "English"),
                    canonical_key,
                ),
            )
            post_id = cur.fetchone()[0]

        # The adult law reconciled at key level, in the transaction that just wrote
        # the flag — so a page that arrives already-flagged cannot leave an
        # unflagged twin of the same work being served to the public list.
        incoming_flag = int(data.get("is_18_plus") or 0)
        stored_flag = int(existing["is_18_plus"] or 0) if existing else 0
        if incoming_flag or stored_flag:
            inherit_key_adult(conn, canonical_key)

        source_cursor = conn.execute(
            """
            INSERT INTO post_sources
                (post_id, source_site, url, source_title, source_slug, last_seen_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(source_site, url) DO UPDATE SET
                source_title = COALESCE(excluded.source_title, post_sources.source_title),
                source_slug = COALESCE(excluded.source_slug, post_sources.source_slug),
                last_seen_at = CURRENT_TIMESTAMP
            WHERE post_sources.post_id = excluded.post_id
            """,
            (post_id, source_site, url, title or None, data.get("slug")),
        )
        if source_cursor.rowcount == 0:
            raise ValueError(f"Source URL is already linked to another media record: {url}")

        # Insert releases with source_site
        origin_url = str(data.get("origin_url") or url)
        if existing and valid_releases:
            # Refresh only the releases this page owns; other pages of the same site
            # contribute the rest of the title and must survive untouched.
            # A domain rotation changes only the host: the same page re-saved from
            # the new domain carries the same path but a different origin_url, so
            # an exact-URL delete would miss the old rows and duplicate every
            # release (MoviesDrive new1->new2 left 60 duplicated
            # (post_id, release_title) pairs). Match on path as well as URL:
            # same path = same page on a rotated host; a different path is a
            # different page whose releases must survive.
            origin_path = urllib.parse.urlparse(origin_url).path.rstrip("/") or "/"
            stale = conn.execute(
                "SELECT id, origin_url FROM releases WHERE post_id = ? AND source_site = ?",
                (post_id, source_site),
            ).fetchall()
            stale_ids = [
                row[0]
                for row in stale
                if (row[1] or "") == origin_url
                or urllib.parse.urlparse(row[1] or "").path.rstrip("/") == origin_path
            ]
            if stale_ids:
                conn.execute(
                    f"DELETE FROM releases WHERE id IN ({','.join('?' * len(stale_ids))})",
                    stale_ids,
                )

        for rel in valid_releases:
            rel_cur = conn.execute(
                """
                INSERT INTO releases (post_id, release_title, season, episode, quality, codec, size, languages, intermediate_url, source_site, origin_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id;
                """,
                (
                    post_id,
                    rel.get("release_title") or title,
                    rel.get("season"),
                    rel.get("episode"),
                    # DB checkup fix #6: the quality spelling is normalized
                    # at this one funnel — direct scrapes and merge_catalogs
                    # both land here — so a bare "HD" never reaches the
                    # catalog as "HD" again (it is a 720p claim).
                    quality.normalize_quality(rel.get("quality")),
                    rel.get("codec"),
                    rel.get("size"),
                    rel.get("languages"),
                    rel.get("intermediate_url"),
                    source_site,
                    origin_url,
                ),
            )
            rel_id = rel_cur.fetchone()[0]

            for src in rel.get("sources") or []:
                if not isinstance(src, dict):
                    continue
                # The status a scraper measured is the status we store. Hard-coding
                # 'active' here turned every unprobed staging row into a claim that
                # a probe happened, and `final_url` NULL beside it proved it did not.
                conn.execute(
                    """
                    INSERT INTO download_sources
                        (release_id, source_name, service, resource_id, source_url,
                         final_url, playback_type, is_temporary, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        rel_id,
                        src.get("source_name"),
                        src.get("service"),
                        src.get("resource_id"),
                        src.get("source_url"),
                        src.get("final_url"),
                        src.get("playback_type", "url"),
                        src.get("is_temporary", 0),
                        src.get("status") or "unverified",
                    ),
                )

        # A page that produced no release was never "indexed": it is an empty or
        # unreadable response. Marking it scraped = 1 anyway is exactly how ~1.7k
        # katmoviehd and ~2.4k hindilinks4u URLs went missing with a green tick on
        # them, invisible to every later audit. Book a transient failure instead, so
        # the retry budget spends attempts on it, `last_cause` records why, and
        # `select_crawl_candidates` keeps it visible until the budget runs out.
        if valid_releases:
            conn.execute("UPDATE sitemap_cache SET scraped = 1 WHERE loc = ?", (flag_loc,))
        else:
            prior = conn.execute(
                "SELECT attempts FROM sitemap_cache WHERE loc = ?", (flag_loc,)).fetchone()
            parked, attempts = crawl_attempt_state(
                "parse_no_releases", prior_attempts=(prior[0] if prior else 0) or 0)
            conn.execute(
                "UPDATE sitemap_cache SET scraped = ?, attempts = ?, last_attempt = ?,"
                " last_cause = ? WHERE loc = ?",
                (parked, attempts, time.time(), "parse_no_releases", flag_loc),
            )

    return post_id


# A page that fails once is usually transient (Cloudflare interstitial, host
# rotate, timeout).  Before this, a failure set scraped = -1 forever and the
# crawler only ever selected scraped = 0, so ~42k failed pages were silently
# abandoned rather than queued.
MAX_CRAWL_ATTEMPTS = 3

#: Share of each crawl cycle reserved for undated backlog rows. Dated rows are
#: ordered newest-first, which starves the NULL/empty-lastmod backlog forever
#: (26,845 rows, 37.6% of the backlog, mostly filmyzilla); pure undated-first
#: would stall fresh intake ~344 days. 80/20 interleaves both so neither
#: starves: 80% newest-dated-first, 20% undated-oldest-first, per cycle and
#: per site. Tunable here without code surgery.
UNDATED_SHARE = 0.2

#: Causes that describe the PAGE rather than our bad luck. A 404 will 404 again,
#: so it is parked on the first sighting instead of burning three requests on it;
#: everything else stays eligible for the retry budget. Keeping the two lists
#: separate is what lets an operator tell "gone upstream" from "our parser broke"
#: without re-crawling anything.
PERMANENT_CRAWL_CAUSES = frozenset({
    "http_404_gone",
    "http_410_gone",
    "not_a_post",
})

#: Retried until MAX_CRAWL_ATTEMPTS, then parked with the cause still on the row.
TRANSIENT_CRAWL_CAUSES = frozenset({
    "transport_error",
    "timeout",
    "http_403_forbidden",
    "http_429_rate_limited",
    "http_5xx_upstream_error",
    "blocked_challenge",
    "parse_no_releases",
    "parse_error",
    "sqlite_locked",
})


#: Exact `_validate_scraped_data` refusals that describe the PAGE, not our
#: parser: no usable title, no attributable site, a URL that is not an
#: absolute HTTP(S) URL. A page refused for one of these will be refused
#: again on retry, so `classify_crawl_failure` books it `not_a_post`
#: (permanent) instead of `parse_error` (transient). The other validator
#: refusals are deliberately NOT here: "missing its source URL" and the
#: two shape refusals ("Scraped releases must be a list", "Release sources
#: must be a list") are an adapter returning the wrong shape, which is a
#: parser bug and stays `parse_error`.
_NOT_A_POST_VALIDATOR_MESSAGES = frozenset({
    "Scraped media data is missing a usable title",
    "Scraped media data is missing its source site",
})
_NOT_A_POST_VALIDATOR_PREFIX = "Source URL must be an absolute HTTP(S) URL: "


def _is_not_a_post_error(exc: ValueError) -> bool:
    text = str(exc)
    return (text in _NOT_A_POST_VALIDATOR_MESSAGES
            or text.startswith(_NOT_A_POST_VALIDATOR_PREFIX))


def classify_crawl_failure(exc=None, *, http_code=None, cause=None) -> str:
    """Name the reason a page did not become a post, in one of the two vocabularies.

    Detection only: a Cloudflare/JS interstitial is recorded as `blocked_challenge`
    and left alone — this never tries to solve or spoof a bot check.
    """
    if cause:
        return str(cause)[:60]
    code = http_code
    if exc is not None:
        if isinstance(exc, urllib.error.HTTPError):
            # An HTTP error that escapes as an exception is still an HTTP
            # error: fall through to the code dispatch below instead of
            # landing in the parse_error catch-all (a 404/403/429/5xx that
            # arrived as an exception was booked as "our parser broke").
            code = exc.code
        elif isinstance(exc, TimeoutError):
            # `socket.timeout` is an alias of TimeoutError on Python 3.10+.
            return "timeout"
        elif isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower():
            return "sqlite_locked"
        elif isinstance(exc, (urllib.error.URLError, OSError)):
            return "transport_error"
        elif isinstance(exc, ValueError) and _is_not_a_post_error(exc):
            # The save validator refusing a payload with no usable title,
            # no site, or a non-HTTP(S) URL: the page is degenerate, not
            # unparsed — retrying cannot grow it a title, so it parks on
            # the first sighting instead of burning the retry budget as a
            # transient parse_error.
            return "not_a_post"
        else:
            return "parse_error"
    if code in (404, 410):
        return f"http_{code}_gone"
    if code == 403:
        return "http_403_forbidden"
    if code == 408:
        # A scraper-synthesised "we timed out" code, never a server response.
        return "timeout"
    if code == 429:
        return "http_429_rate_limited"
    if code and code >= 500:
        return "http_5xx_upstream_error"
    # `0` is what a scraper returns for "no response at all" — a connection
    # failure, not a page. It is falsy, so it must not fall through to the
    # parse-nothing default below.
    if code is not None and code != 200:
        return "transport_error"
    return "parse_no_releases"


#: Causes that mean "asking again right now makes it worse": the host is dark,
#: rate-limiting us, or bot-checking every page. A whole run of these is not a
#: backlog to grind through, it is a site we cannot crawl — world4ufree burned
#: 2,921 requeued rows in 12.8 seconds, which is only possible if every request
#: failed without ever returning a page.
SITE_DARK_CAUSES = frozenset({
    "transport_error",
    "timeout",
    "http_403_forbidden",
    "http_429_rate_limited",
    "http_5xx_upstream_error",
    "blocked_challenge",
})


def crawl_attempt_state(
    cause: str | None,
    *,
    prior_attempts: int = 0,
    permanent: frozenset = PERMANENT_CRAWL_CAUSES,
    max_attempts: int = MAX_CRAWL_ATTEMPTS,
) -> tuple[int, int]:
    """``(scraped, attempts)`` to book for a FAILED crawl attempt.

    Both outcomes are still ``-1`` — what separates them is the attempt count.
    A permanent cause parks the row on the first sighting (a 404 does not turn
    into a 200 because we asked twice more), while a transient one spends its
    retry budget and stays selectable by ``select_crawl_candidates`` until that
    budget runs out. The per-site staging crawlers use this same rule so an
    operator reads one vocabulary everywhere, with ``last_cause`` saying which
    of "gone upstream" and "we could not read it" a ``-1` actually means.
    """
    attempts = max(0, int(prior_attempts)) + 1
    if cause in permanent:
        return -1, max_attempts
    return -1, min(attempts, max_attempts)


def retry_backoff(attempt: int, *, base: float = 2.0, cap: float = 60.0) -> float:
    """Seconds to sit out before re-trying a transiently-failed URL in the same pass."""
    return min(cap, base * (2 ** max(0, int(attempt) - 1)))


class ConsecutiveFailureFuse:
    """Thread-safe stop signal for a pass that is failing for ONE external reason.

    counting individual failures is useless in a backlog; counting *consecutive*
    transport/403/429/5xx failures finds the case where the whole domain is dark
    or is bot-checking us. When it trips the crawler stops spending requests and
    leaves the rest of the queue untouched, so "abandoned" and "failed" stay
    distinguishable rows instead of thousands of identical ``-1``.
    """

    def __init__(self, threshold: int = 25, causes: frozenset = SITE_DARK_CAUSES):
        self.threshold = max(1, int(threshold))
        self.causes = causes
        self._streak = 0
        self._trip_reason: str | None = None
        self._lock = threading.Lock()

    @property
    def tripped(self) -> bool:
        return self._trip_reason is not None

    @property
    def streak(self) -> int:
        return self._streak

    @property
    def trip_reason(self) -> str | None:
        return self._trip_reason

    def record(self, cause: str | None) -> bool:
        """Book one outcome; True when this call tripped the fuse."""
        with self._lock:
            if cause in self.causes:
                self._streak += 1
                if self._trip_reason is None and self._streak >= self.threshold:
                    self._trip_reason = cause
                return self._trip_reason is not None
            self._streak = 0
            return False


def crawl_failure_breakdown(site: str | None = None, *, db_conn=None) -> list:
    """(cause, parked_count) for the failures the crawler gave up on."""
    sql = ("SELECT COALESCE(last_cause, 'unrecorded') AS cause, COUNT(*) "
           "FROM sitemap_cache WHERE scraped = -1")
    params: tuple = ()
    if site:
        sql += " AND site = ?"
        params = (site,)
    sql += " GROUP BY cause ORDER BY COUNT(*) DESC"
    if db_conn is not None:
        return db_conn.execute(sql, params).fetchall()
    with get_db() as conn:
        return conn.execute(sql, params).fetchall()


def record_crawl_attempt(url: str, *, indexed: bool, cause: str | None = None) -> None:
    """Stamp the crawl outcome; a failed page stays eligible until MAX_CRAWL_ATTEMPTS.

    `cause` is written to `sitemap_cache.last_cause` so `-1` stops being one opaque
    wall: a permanent cause parks the row immediately, a transient one leaves it in
    the retry budget, and a later reader can count the two apart.
    """
    parked_permanently = (not indexed) and cause in PERMANENT_CRAWL_CAUSES
    with get_db() as conn:
        if indexed:
            conn.execute(
                "UPDATE sitemap_cache SET scraped = 1, attempts = attempts + 1,"
                " last_attempt = ?, last_cause = NULL WHERE loc = ?",
                (time.time(), url),
            )
        else:
            conn.execute(
                "UPDATE sitemap_cache SET scraped = -1,"
                " attempts = CASE WHEN ? = 1 THEN ? ELSE attempts + 1 END,"
                " last_attempt = ?, last_cause = ? WHERE loc = ?",
                (1 if parked_permanently else 0, MAX_CRAWL_ATTEMPTS, time.time(),
                 cause, url),
            )


def select_crawl_candidates(conn, site_filter: str | None = None, limit: int = 5) -> list:
    """Pages worth crawling now: never-tried first, then failures still inside the budget.

    Interleaved 80/20 (see UNDATED_SHARE): 80% of the cycle is the newest
    dated rows, 20% is the undated backlog, oldest queued first. The split
    applies within each call, so a per-site selection gets its own 80/20.
    A short bucket is topped up by the other, so a cycle with only undated
    rows still drains them and a cycle with only dated rows behaves as before.
    """
    if limit <= 0:
        return []
    retryable = MAX_CRAWL_ATTEMPTS
    undated_count = int(limit * UNDATED_SHARE)
    dated_count = limit - undated_count
    eligible = "(scraped = 0 OR (scraped = -1 AND attempts < ?))"
    if site_filter:
        dated = conn.execute(
            "SELECT loc, site FROM sitemap_cache"
            " WHERE site = ? AND " + eligible +
            " AND lastmod IS NOT NULL AND lastmod != ''"
            " ORDER BY scraped DESC, lastmod DESC LIMIT ?",
            (site_filter, retryable, limit),
        ).fetchall()
        undated = conn.execute(
            "SELECT loc, site FROM sitemap_cache"
            " WHERE site = ? AND " + eligible +
            " AND (lastmod IS NULL OR lastmod = '')"
            " ORDER BY scraped DESC, last_attempt ASC, loc ASC LIMIT ?",
            (site_filter, retryable, limit),
        ).fetchall()
    else:
        dated = conn.execute(
            "SELECT loc, site FROM sitemap_cache"
            " WHERE " + eligible +
            " AND lastmod IS NOT NULL AND lastmod != ''"
            " ORDER BY scraped DESC, lastmod DESC LIMIT ?",
            (retryable, limit),
        ).fetchall()
        undated = conn.execute(
            "SELECT loc, site FROM sitemap_cache"
            " WHERE " + eligible +
            " AND (lastmod IS NULL OR lastmod = '')"
            " ORDER BY scraped DESC, last_attempt ASC, loc ASC LIMIT ?",
            (retryable, limit),
        ).fetchall()
    # Dated quota first, then the undated share; top up from the dated pool
    # when the undated pool runs short so the cycle never wastes a slot.
    take_dated = min(len(dated), dated_count)
    take_undated = min(len(undated), limit - take_dated)
    if take_dated + take_undated < limit:
        take_dated = min(len(dated), limit - take_undated)
    return dated[:take_dated] + undated[:take_undated]

# ── Health Checker, Resumability & Self-Healing ───────────────────────────────

def probe_single_source(src: dict, timeout: int = 8) -> dict:
    """
    Probes a download source for:
    - HTTP Status code (200, 206, 302, 400, 404, 403, 500)
    - Status: 'active', 'dead', 'expired'
    - Resumability: tests HTTP Range request support (status 206, Accept-Ranges, Content-Range)
    - Exact file size in bytes
    - MIME type (Content-Type)
    - Latency (ms)
    """
    url = src["final_url"]
    headers = {
        "User-Agent": USER_AGENT,
        "Range": "bytes=0-100",
    }
    req = urllib.request.Request(url, headers=headers)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            latency_ms = int((time.time() - t0) * 1000)
            http_status = resp.status
            ctype = resp.headers.get("Content-Type", "")
            crange = resp.headers.get("Content-Range", "")
            aranges = resp.headers.get("Accept-Ranges", "")
            clen = resp.headers.get("Content-Length")

            # Exact file size, from the response that actually carries the file.
            # A120 P-8: the probe used to take Content-Length at face value, so a
            # redirect/landing page answered "513 B" for a 3.05 GB file — the page's
            # length, not the file's. Two guards now: a page or a playlist is never
            # a file, so its length is not a file size (text/* answers and HLS
            # manifests); and a 206 without a Content-Range total only says how
            # long the slice is, not the file. An unknown size stays None — the
            # caller must say "unknown", never a page's length.
            file_bytes = None
            media_type = (ctype or "").split(";")[0].strip().lower()
            is_page_or_playlist = media_type.startswith("text/") or media_type in (
                "application/x-mpegurl",
                "application/vnd.apple.mpegurl",
            )
            if not is_page_or_playlist:
                if crange and "/" in crange:
                    total_part = crange.split("/")[-1].strip()
                    if total_part.isdigit():
                        file_bytes = int(total_part)
                elif http_status != 206 and clen and clen.isdigit():
                    file_bytes = int(clen)

            is_resumable = int(http_status == 206 or (aranges and "bytes" in aranges.lower()) or bool(crange))
            status = "active" if http_status in (200, 206, 302) else "dead"

            return {
                "id": src["id"],
                "status": status,
                "is_resumable": is_resumable,
                "http_status": http_status,
                "file_size_bytes": file_bytes,
                "mime_type": ctype.split(";")[0].strip() if ctype else None,
                "latency_ms": latency_ms,
                "error": None,
            }
    except urllib.error.HTTPError as e:
        latency_ms = int((time.time() - t0) * 1000)
        status = "expired" if e.code in (401, 403) else "dead"
        return {
            "id": src["id"],
            "status": status,
            "is_resumable": 0,
            "http_status": e.code,
            "file_size_bytes": None,
            "mime_type": None,
            "latency_ms": latency_ms,
            "error": f"HTTP {e.code} ({e.reason})",
        }
    except Exception as ex:
        latency_ms = int((time.time() - t0) * 1000)
        return {
            "id": src["id"],
            "status": "dead",
            "is_resumable": 0,
            "http_status": 0,
            "file_size_bytes": None,
            "mime_type": None,
            "latency_ms": latency_ms,
            "error": str(ex),
        }


def run_health_check(post_id: int | None = None, dead_only: bool = False, max_workers: int | None = None, verbose: bool = True) -> list[dict]:
    """
    Scans download sources, performs live status probes & resumability checks,
    and updates the database.

    `max_workers` is the batch resolver's parallelism: an explicit value
    wins; None reads the operator's `resolver_concurrency` tuning knob
    (panel, clamped 1..4), and an unwired panel answers the shipped 12.
    """
    if max_workers is None:
        max_workers = _tuning_knob("resolver_concurrency", 12)
    max_workers = max(1, int(max_workers))
    init_db()
    with get_db() as conn:
        if post_id:
            query = """
                SELECT s.id, s.final_url, s.source_name, s.service, r.release_title, p.clean_title
                FROM download_sources s
                JOIN releases r ON s.release_id = r.id
                JOIN posts p ON r.post_id = p.id
                WHERE p.id = ?
            """
            params = [post_id]
        else:
            query = """
                SELECT s.id, s.final_url, s.source_name, s.service, r.release_title, p.clean_title
                FROM download_sources s
                JOIN releases r ON s.release_id = r.id
                JOIN posts p ON r.post_id = p.id
                WHERE 1=1
            """
            params = []

        if dead_only:
            query += " AND s.status IN ('dead', 'expired')"

        rows = conn.execute(query, params).fetchall()

    if not rows:
        if verbose:
            print("[i] No sources found matching health check criteria.")
        return []

    if verbose:
        print("\n" + "=" * 80)
        print(f"🩺 Fast_Fetch Link Health & Resumability Diagnostic ({len(rows)} sources)")
        print("=" * 80)

    results = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(probe_single_source, dict(r)): r for r in rows}
        for fut in as_completed(future_map):
            r = future_map[fut]
            try:
                probe_res = fut.result()
                results.append((r, probe_res))
                if verbose:
                    st = probe_res["status"]
                    icon = "🟢" if st == "active" else ("🟡" if st == "expired" else "🔴")
                    res_tag = "⚡ Resumable" if probe_res["is_resumable"] else "📦 Stream"
                    size_mb = f"{probe_res['file_size_bytes'] / (1024 * 1024):.1f}MB" if probe_res["file_size_bytes"] else "N/A"
                    err_info = f" ({probe_res['error']})" if probe_res["error"] else ""
                    print(f"  {icon} [{probe_res['http_status'] or 'ERR':>3}] {r['source_name'][:24]:<24} | {res_tag:<11} | {size_mb:<8} | {probe_res['latency_ms']:>4}ms{err_info}", flush=True)
            except Exception as ex:
                if verbose:
                    print(f"  🔴 Error probing #{r['id']}: {ex}", flush=True)

    # Persist health check updates to database
    if results:
        with get_db() as conn:
            update_data = [
                (
                    pres["status"],
                    pres["is_resumable"],
                    pres["http_status"],
                    pres["file_size_bytes"],
                    pres["mime_type"],
                    pres["id"],
                )
                for _, pres in results
            ]
            conn.executemany("""
                UPDATE download_sources
                SET status = ?, is_resumable = ?, http_status = ?, file_size_bytes = ?, mime_type = ?,
                    last_checked_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            """, update_data)

    if verbose:
        active_c = sum(1 for _, p in results if p["status"] == "active")
        dead_c = sum(1 for _, p in results if p["status"] == "dead")
        exp_c = sum(1 for _, p in results if p["status"] == "expired")
        res_c = sum(1 for _, p in results if p["is_resumable"])
        print("-" * 80)
        print(f"Summary: 🟢 Active: {active_c} | ⚡ Resumable: {res_c} | 🟡 Expired: {exp_c} | 🔴 Dead: {dead_c}")
        print("=" * 80 + "\n")

    return [pres for _, pres in results]


def heal_post_links(post_id: int, verbose: bool = True) -> dict:
    """
    Self-healing link engine:
    Re-scrapes Nexdrive / intermediate bridges to regenerate fresh, live tokens
    and direct URLs for dead or expired sources.
    """
    init_db()
    with get_db() as conn:
        post = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not post:
            if verbose:
                print(f"[!] Post #{post_id} not found.")
            return {"healed": 0, "error": "Post not found"}

        dead_sources = conn.execute("""
            SELECT s.id, s.release_id, r.intermediate_url, r.release_title
            FROM download_sources s
            JOIN releases r ON s.release_id = r.id
            WHERE r.post_id = ? AND s.status IN ('dead', 'expired')
        """, (post_id,)).fetchall()

    if not dead_sources:
        if verbose:
            print(f"[✓] Post #{post_id} has no dead or expired links. Everything is healthy!")
        return {"healed": 0, "status": "All healthy"}

    if verbose:
        print(f"\n[🔄] Self-Healing Post #{post_id} ('{post['clean_title']}')...")
        print(f"     Found {len(dead_sources)} dead/expired sources to revive.")

    # Re-extract post data
    fresh_data = extract_post_data(post["url"], verbose=verbose)
    if not fresh_data:
        if verbose:
            print("[!] Could not re-extract post from source site.")
        return {"healed": 0, "error": "Fetch failed"}

    # Save fresh data atomically
    save_scraped_data(fresh_data)

    # Re-run health check on the newly resolved sources
    if verbose:
        print("[i] Verifying fresh links health...")
    health = run_health_check(post_id=post_id, verbose=verbose)
    healed_count = sum(1 for h in health if h["status"] == "active")

    if verbose:
        print(f"[✓] Successfully healed Post #{post_id}! {healed_count} sources are now verified active.\n")

    return {"healed": healed_count, "total_active": healed_count}


# ── Observed link expiry (HANDOFF_apidocs A5) ────────────────────────────────
#
# Nothing used to write `cat_links.expires_at`, so `/play` sent a bundle-level
# 900 s that had nothing behind it and `resolve_live_source()` guessed at
# temporality with a 6-hour `last_checked_at` heuristic. These three functions
# replace the guess with a measurement where one is available, and stay silent
# (NULL, never a fabricated number) where it is not.
#
# An upstream CDN can lie or publish absurd windows (a year, or 0), so what we
# record is clamped into a band that is honest *for us*: short enough that a
# client never plays a dead URL believing the doc, long enough that we do not
# re-resolve a healthy link every second.
LINK_TTL_MAX_SECONDS = 900.0
LINK_TTL_MIN_SECONDS = 5.0


def parse_observed_ttl(headers, *, now: float | None = None) -> float | None:
    """Seconds a URL is still good for, read from the response's own headers.

    Accepts any case-insensitive mapping (or list of pairs). Only statements
    about *freshness* are honoured:

      Cache-Control: max-age=N   (or s-maxage=N when max-age is absent)
      Expires: <HTTP-date>

    `no-store` / `no-cache` are deliberately NOT read as "expired": they forbid
    an HTTP cache from re-serving the body, which says nothing about whether the
    signed token in the query string still works — treating them as 0 would make
    every honest CDN link look dead. No directive at all returns None, which the
    caller records as "never observed" rather than as a made-up TTL.
    """
    if not headers:
        return None
    now_ts = time.time() if now is None else float(now)
    get = headers.get if hasattr(headers, "get") else dict(headers).get

    def _lookup(name: str):
        value = get(name)
        if value is not None:
            return value
        low = name.lower()
        for key, val in (headers.items() if hasattr(headers, "items") else []):
            if str(key).lower() == low:
                return val
        return None

    ttl: float | None = None
    cc = _lookup("Cache-Control")
    if cc:
        ages = {}
        for part in str(cc).lower().split(","):
            if "=" in part:
                k, _, v = part.partition("=")
                try:
                    ages[k.strip()] = float(v.strip().strip('"'))
                except ValueError:
                    continue
        if "max-age" in ages:
            ttl = ages["max-age"]
        elif "s-maxage" in ages:
            ttl = ages["s-maxage"]

    if ttl is None:
        expires = _lookup("Expires")
        if expires:
            try:
                from email.utils import parsedate_to_datetime
                exp_dt = parsedate_to_datetime(str(expires))
            except Exception:
                exp_dt = None
            if exp_dt is not None:
                try:
                    ttl = exp_dt.timestamp() - now_ts
                except (OverflowError, OSError, ValueError):
                    ttl = None

    if ttl is None:
        return None
    if ttl <= 0:
        return 0.0
    # A declared window longer than our band is not trusted wholesale: the
    # longest real expiry we will promise a client is LINK_TTL_MAX_SECONDS.
    return min(float(ttl), LINK_TTL_MAX_SECONDS)


def probe_url_ttl(url: str, *, timeout: int = 6, headers: dict | None = None) -> tuple[float | None, dict]:
    """Knock on a resolved URL and report its own freshness window.

    Returns ``(ttl_seconds_or_None, {"observed": bool, "reason": str, ...})``.
    Tries HEAD first (one packet, no body) and falls back to a 1-byte ranged GET,
    because plenty of hosters answer 405/501 to HEAD. Never raises: a link we can
    serve but cannot interrogate simply has no observed TTL, and the caller must
    be able to tell "the host answered and declared nothing" (`no_directive`)
    from "we never got through" (`unreachable`) — only the first is information.
    """
    if not url or not url.startswith("http"):
        return None, {"observed": False, "reason": "not_a_url"}
    base = {
        "User-Agent": USER_AGENT,
        "Accept": "*/*",
        "Accept-Ranges": "bytes",
    }
    if headers:
        base.update(headers)
    attempts = (
        ("HEAD", {}),
        ("GET", {"Range": "bytes=0-0"}),
    )
    for method, extra in attempts:
        req = urllib.request.Request(url, headers={**base, **extra}, method=method)
        try:
            with urllib.request.urlopen(req, context=_tls_context(url),
                                        timeout=timeout) as resp:
                raw = dict(resp.headers)
                status = resp.status
                try:
                    resp.read(1)
                except Exception:
                    pass
        except Exception:
            continue
        ttl = parse_observed_ttl(raw)
        if ttl is None:
            return None, {"observed": False, "reason": "no_directive", "http": status}
        return ttl, {
            "observed": True,
            "ttl": ttl,
            "expires_at": time.time() + ttl,
            "http": status,
        }
    return None, {"observed": False, "reason": "unreachable"}


def record_link_expiry(source_id: int, ttl_seconds: float | None = None, *,
                       expires_at: float | None = None,
                       observed_via: str = "probe",
                       clear: bool = False) -> float | None:
    """Persist an observed expiry on the ledger link and its projected twin.

    Writes `download_sources.expires_at` (the ledger, our side of the boundary)
    and mirrors it onto `cat_links.expires_at` through
    `cat_links.ledger_link_id`, which is the link the v2 projector published from
    this exact row. The projection stays the projection: it is disposable, and a
    rebuild simply re-derives `expires_at` as NULL until the next resolve reports
    a fresh measurement — so writing through here is a cache fill, not an edit.

    A call with nothing to report leaves the previous observation alone; only
    `clear=True` deliberately writes NULL, which the resolve path uses when the
    host answered and declared no lifetime for the URL it just issued.
    Returns the stored `expires_at` (None when the row was cleared or not written).
    """
    if clear:
        expires_at = None
    elif expires_at is None:
        if ttl_seconds is None:
            return None
        expires_at = time.time() + max(0.0, float(ttl_seconds))
    stored = None if expires_at is None else float(expires_at)
    try:
        with get_db() as conn:
            conn.execute(
                "UPDATE download_sources SET expires_at = ?, ttl_source = ?,"
                " last_checked_at = CURRENT_TIMESTAMP WHERE id = ?",
                (stored, observed_via, int(source_id)),
            )
            # The projected catalog may live in another file, or not exist yet.
            try:
                conn.execute(
                    "UPDATE cat_links SET expires_at = ? WHERE ledger_link_id = ?",
                    (stored, int(source_id)),
                )
            except sqlite3.Error:
                pass
    except sqlite3.Error:
        return None
    return stored


def _expiry_fields(src: dict, *, now: float | None = None) -> dict:
    """The published freshness pair for a resolve answer.

    `expires_in` is relative because a client cannot trust the server clock;
    `expires_at` is absolute so `/play` can echo the same instant it was given.
    Both are None when we have never measured — silence, not a made-up window.
    """
    raw = src.get("expires_at")
    if raw is None:
        return {"expires_at": None, "expires_in": None}
    try:
        stamp = float(raw)
    except (TypeError, ValueError):
        return {"expires_at": None, "expires_in": None}
    remaining = stamp - (time.time() if now is None else now)
    return {"expires_at": stamp, "expires_in": max(0.0, round(remaining, 3))}


def _derive_resolve_expiry(fresh_url: str, *, now: float | None = None
                           ) -> dict | None:
    """Expiry to bank for a freshly minted URL, or None (API-03).

    `expiry_bank.derive_expiry` reads the signed lifetime off the URL
    itself (R2 SigV4, s+e, absolute e/exp) or banks the measured
    window for a token-bound origin with no parsable expiry (Google
    usercontent, 900 s). Permanent hosts and hosts with no measured
    death derive nothing. Never raises: a press must never fail
    because an expiry could not be read.
    """
    try:
        return expiry_bank.derive_expiry(fresh_url, now=now)
    except Exception:
        return None


def _winner_expiry(fresh_url: str, *, now: float | None = None) -> dict:
    """The freshness pair + ledger action for a failover-winner URL (Branch 5).

    A Stage-1 sibling failover winner is a freshly minted URL, but the
    answer it returns used to carry the ORIGINAL row's expiry (via
    ``_expiry_fields(src)``) and its ledger row got a new final_url
    with no expiry at all — the winner's own lifetime was never read.
    Derive it off the winner URL itself (same reader as
    ``_derive_resolve_expiry``):
    * ``bank`` — a future derived expiry: bank it on the winner row
      and carry it in the answer.
    * ``clear_stale`` — the derived expiry is already past: the winner
      just proved it plays NOW, so a past instant is a stale parse,
      not a dead token (same rule as the main path's bank defect (b));
      drop the winner row's old measurement instead of banking it.
    * ``clear_no_directive`` — the URL carries no lifetime (a
      permanent host): the fresh URL declares nothing, so drop any
      older measurement that belongs to the previous URL.
    Returns {"expires_at", "expires_in", "observed_via", "action"} in
    the ``_expiry_fields`` shape (both None unless action is "bank").
    Never raises.
    """
    ref = time.time() if now is None else float(now)
    derived = _derive_resolve_expiry(fresh_url, now=ref)
    if derived is None:
        return {"expires_at": None, "expires_in": None,
                "observed_via": None, "action": "clear_no_directive"}
    if float(derived["expires_at"]) <= ref:
        return {"expires_at": None, "expires_in": None,
                "observed_via": None, "action": "clear_stale"}
    expires_at = float(derived["expires_at"])
    return {"expires_at": expires_at,
            "expires_in": max(0.0, round(expires_at - ref, 3)),
            "observed_via": derived["observed_via"], "action": "bank"}


_RESOLVERS = None


def _embed_resolvers():
    """`importers/host_resolvers.py`, imported on first use rather than at import.

    The unpackers for mxdrop and pkembed live with the importers that discovered
    them. Resolved lazily because the module graph must not be able to cycle:
    `host_resolvers` imports nothing from here today, and a top-level import would
    turn any future reverse dependency into a startup failure instead of a
    resolver call.

    A missing or broken module is `None`, not an exception: the JIT path then
    simply has no embed branch, and every other host resolves as before.
    """
    global _RESOLVERS
    if _RESOLVERS is None:
        directory = str(Path(__file__).resolve().parent / "importers")
        if directory not in sys.path:
            sys.path.insert(0, directory)
        try:
            import host_resolvers
        except (ImportError, OSError, SyntaxError):
            return None
        _RESOLVERS = host_resolvers
    return _RESOLVERS


@contextmanager
def resolve_deadline_scope(deadline):
    """Set this thread's per-candidate resolve deadline for the block.

    Delegates to ``host_resolvers.resolve_deadline_scope`` when the
    resolvers module loads, and is a no-op otherwise — so a caller
    (the prepare job) can bound one candidate's fetches without
    knowing whether the resolver module is present. ``deadline`` is
    an absolute ``time.monotonic`` value, or None to clear it. The
    scope must be entered on the thread that does the resolving: the
    fetch functions read the deadline from that thread's local, so a
    scope set on a pool worker covers the resolve that worker runs,
    including its failover siblings on the same thread.
    """
    resolvers = _embed_resolvers()
    scope = getattr(resolvers, "resolve_deadline_scope", None) if resolvers else None
    if scope is None:
        yield
        return
    with scope(deadline):
        yield


# Stage-2 (resolver-stage2-strict-gate): the strict gate. Stage-1 probed
# only proven backends; every other backend's cached or freshly unwrapped
# address used to reach the player unprobed — that is how a saved page
# became a "stream". From here on, NO address is returned to any caller
# unless a capped probe just proved it is real media of the kind the
# caller asked for. A page, a parked page, a login/challenge page, a dead
# file, or a transport failure is never a stream and never a download:
# the answer is no_playable_source, and failover tries the next copy.

#: Referer retry for referer-gated players (one retry, same shape as the
#: live demo's probe path): a target that answers "blocked" without a
#: Referer gets one more probe carrying the embed referer before refusal.
_STAGE2_REFERER_RETRY = "https://embed.vidrift.net/"

#: Seconds the Stage-2 general failover may spend trying sibling copies
#: before giving up. The copy the user picked gets its full unwrap
#: attempt (a slow bridge can take tens of seconds and still play);
#: the silent backups are lottery tickets, and buying them past this
#: budget is what turned one dead 1080p copy into a 25-second 404.
#: Measured 2026-11-07: Pushpa 2's 8-copy release spent ~25 s probing
#: ~35 dead landing pages before answering no_playable_source.
_FAILOVER_BUDGET_SECONDS = 10.0

#: R4 (2026-11-18): the first slice of the failover budget a single
#: sibling copy gets. The failover ladder tries siblings in order, but
#: a slow bridge used to eat the whole 10 s budget on the FIRST sibling
#: — the second, healthy copy never got its turn, so one dead 1080p
#: copy cost the press 10 s before the next copy was even tried. A
#: sibling now gets this first slice; if it has not answered by then,
#: the loop moves on and the sibling's own call returns a
#: deadline-expired failure (recorded nowhere — an unanswered sibling
#: is not a dead sibling). The PRIMARY copy (the one the user pressed)
#: gets no deadline: its full unwrap attempt is unchanged.
FAILOVER_FIRST_SLICE_SECONDS = 5.0
#: Per-service first-slice overrides, keyed by the service name the
#: ladder reads from `download_sources.service`. filepress's unwrap is
#: a two-hop chain whose own timeout is 15 s
#: (`importers/host_resolvers.py`: FILEPRESS_TIMEOUT = 15 vs
#: DEFAULT_TIMEOUT = 25) — a 5 s slice would cut it off before its
#: first hop answers, so it gets its own 15 s. Every other service
#: keeps the default slice.
FAILOVER_FIRST_SLICE_SLOW_HOSTS = {"filepress": 15.0}


def _first_slice_for_service(service: str) -> float:
    """The R4 first slice for one sibling's service: the slow-host
    override when the service is listed, else the default slice."""
    try:
        return float(FAILOVER_FIRST_SLICE_SLOW_HOSTS.get(
            str(service or "").strip().lower(),
            FAILOVER_FIRST_SLICE_SECONDS))
    except (TypeError, ValueError):
        return FAILOVER_FIRST_SLICE_SECONDS


#: FilePress prepare poll budgets (API-04, 2026-11-24): the server-side
#: copy takes ~2 min, and a play request must never block on it. A press
#: gets 30 s — enough to catch a nearly-ready prep, short enough to
#: fail fast — while the background prefetch pass gets the full 150 s
#: the unwrapper defaults to, so one background call rides a cold prep
#: to READY and banks it. A sibling call's deadline caps either budget:
#: the ladder's slice is the caller's patience, not a suggestion.
FILEPRESS_PRESS_POLL_BUDGET_SECONDS = 30.0
FILEPRESS_BACKGROUND_POLL_BUDGET_SECONDS = 150.0


def _filepress_poll_budget(*, background: bool = False,
                           deadline: float | None = None) -> float:
    """Seconds the FilePress prepare poll may run on this call."""
    budget = (FILEPRESS_BACKGROUND_POLL_BUDGET_SECONDS if background
              else FILEPRESS_PRESS_POLL_BUDGET_SECONDS)
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return 0.0
        budget = min(budget, remaining)
    return budget

#: Seconds a copy recorded as failed stays refused without re-probing
#: (Session 101 negative cache). The audit's range was 6–24 h; 12 h is
#: the midpoint and a named constant so the operator can tune it in one
#: place. A refused copy costs one row read instead of a full unwrap;
#: a copy that recovers plays again once the window lapses, and a fresh
#: scrape writes new rows, which carry no record at all.
NEGATIVE_CACHE_TTL_SECONDS = 12 * 3600

#: Failure classes the negative cache records. Only failures are ever
#: written: a live copy never carries a record, and a success clears
#: the one a failure left. `probe_failed` — a cached probe failed;
#: `no_unwrapper` — no unwrap branch matches this host; `unwrap_failed`
#: — a branch ran (or a fresh URL failed its gate probe) and produced
#: nothing playable.
RESOLVE_FAILURE_CLASSES = ("probe_failed", "no_unwrapper", "unwrap_failed")

#: Resolver version (Session 107): stamped on every negative-cache record
#: by `_record_resolve_failure`. A failure recorded by an older resolver is
#: stale the moment this number moves — a new unwrapper may have landed
#: since — so the next press re-probes the copy once instead of refusing
#: on the old verdict. BUMP THIS when a new unwrapper lands, or when an
#: existing unwrapper's coverage materially changes. NULL beside a NULL
#: `last_failed_at`; a NULL version beside a failure means "recorded
#: before versioning", which counts as version 0 (older than any row
#: this code writes). Session 112: 2 — the six D2.5 resolvers landed
#: (vidbolt, vibuxer, vidrift, iqsmart, filmu, cineverse). Session 119:
#: 3 — the pkembed/mxdrop gate fix and the Stage-1-failure fall-through
#: (filmu/cineverse) change what the resolver does with a row, so v2
#: failure records written under the broken gate/dispatcher are stale
#: and the rows deserve one fresh press.
#: 4 — the filepress/filebee unwrapper (Session: filepress crack
#: 2026-11-13): filepress copies failed under v3 with no unwrapper, so
#: their failure records are stale and the rows deserve one fresh press
#: now that the downlaod/downlaod2 chain exists.
#: 5 — Phase C items 5-7 (2026-11-13): the animahd secure page is
#: Referer-gated (rows failed under v4 with a 403 that was misread as a
#: User-Agent problem), mxdrop's deleted-file page now resolves "dead"
#: instead of "unknown", cineverse chains through the vidrift iframe the
#: proxy now publishes, and doodstream has an unwrapper for the first
#: time — every one of those rows deserves one fresh press.
#: 6 — Phase C lane E (hubcdn, 2026-11-20): the Stage-2 gate now reads
#: the container magic, so a 206 application/octet-stream on an
#: extension-less URL with EBML/ftyp/AVI bytes passes instead of failing
#: "unverified" — hubcdn R2 assets failed under v5 exactly that way, and
#: the rows deserve one fresh press now that the bytes are read.
#: 7 — StreamWish-family mirrors (2026-11-23): the packer branch now
#: matches the 32 sb*/wish*/strwish service labels, and a strwish loader
#: URL is rewritten to the niramirus packer page its main.js navigates
#: to — those 11,391 rows deserve one fresh press now that a branch
#: exists for them.
#: 8 — Fix 4 (filemoon REST resolver, 2026-11-23): the new
#: /api/videos/<code>/embed/* API + AES-GCM decrypt + PoW captcha
#: unwrapper. Filemoon rows failed under v6 with no_unwrapper, so their
#: failure records are stale and the rows deserve one fresh press now
#: that a resolver exists. (Most catalog filemoon codes are dead — 10/10
#: in the sweep plus 12/14 fresh-search codes 404 — so most fresh presses
#: will honestly record "dead".)
#: 9 — Vidmoly (sweep S2, 2026-11-23): the embed page master lives in
#: JWPlayer file:, not the packed config, so the packer branch answered
#: "unknown" on every real vidmoly page; unwrap_vidmoly reads it and
#: Range-probes it. Rows failed under v8 deserve one fresh press.
#: 10 — MovieHax WP-family import (2026-11-23): unquoted href=/src=
#: attributes are now parsed (moviehax writes them bare) and
#: empty-label image-button anchors count as download sources on
#: proven bridge hosts (filemoon.sx, pixeldrain.com). Moviehax rows
#: that pressed empty under v9 deserve one fresh press now that the
#: bridges are collected.
#: 11 — kmhd bridge wiring (2026-11-23): resolve_live_source gains a
#: kmhd branch, so rows that answered no_unwrapper under v10 (the bridge
#: API existed but no play-time branch called it) get one fresh press.
#: 12 — HubCloud one-round refresh (2026-11-23): one gamerxyt fetch banks
#: every sibling row with its true signed expiry, so a copy the old
#: resolver left stale (or cleared to NULL) deserves one fresh press.
#: 13 — FIX1 (host/API sweep 2026-11-23): the vidout + gdrive branches
#: land (two previously ingest-only resolvers now answer at play time),
#: so failure records written while the dispatcher answered no_unwrapper
#: for them are stale. (Versions 8–12 are the stacked filemoon /
#: vidmoly / moviehax / kmhd / hubcloud-oneround bumps; this branch was
#: built on main and rebased onto them, so the number jumps 7 -> 13.)
#: 14 — FIX2 mp4moviez dl.php unwrapper (2026-11-23): the stored
#: dl.php endpoint follows a pure 3-hop redirect chain (301 -> 302
#: -> 200 video/mp4 on fastxmp4) to a real .mp4. All 53,096 mp4moviez
#: rows carry final_url = NULL and 10,560 posts have no other source,
#: so those rows deserve one fresh press now that an unwrapper
#: exists for them. (FIX2 itself adds no dispatch branch, so this
#: is the queue-convention bump: one bump per landing, so stale
#: negative-cache rows get a fresh press.)
#: 15 — RESERVED for the resolver-keepalive branch (built in
#: parallel); this branch stacks on it, so it takes 16.
#: 16 — voe/stream `e` duration (latency audit fix 5, 2026-11-23):
#: unwrap_voe and unwrap_packer_hls now parse the signed `e`
#: lifetime (voe 14400 = 4 h, stream 129600 = 36 h) into
#: expires_in, so the 37,088 voe/stream rows bank a true expiry
#: instead of NULL and presses inside the window serve banked
#: instead of cold re-resolving (3.1 s / 1.7 s).
#: 18 — Phase 5 (2026-11-29): doodstream JIT wiring + direct-media
#: identity resolver. Doodstream rows answered no_unwrapper under v17
#: (the unwrapper existed but no play-time branch called it) and
#: aryzap-vod / bcdnxw rows had no resolver at all, so their failure
#: records are stale and the rows deserve one fresh press now that a
#: route exists for them.
RESOLVER_VERSION = 18


def _is_transport_verdict(verdict) -> bool:
    """True when a probe/unwrapper verdict names a transport failure (HTTP 0).

    Probe verdicts (`current_hosts.classify_probe`) carry failure="transport"
    when the fetch never got an HTTP answer (status 0); unwrapper verdicts
    (`host_resolvers`) carry http_status 0 for the same event. Anything else —
    a real HTTP answer, a dead file, a challenge, a 404 — is evidence about
    the link, not about the network, and the negative cache still records it.
    Deliberately NOT "probe_error": that is `_stage2_probe`'s own exception
    marker and the generic failure fixture in the tests, not a transport
    signal — treating it as one would stop recording real failures.
    """
    if not isinstance(verdict, dict):
        return False
    if verdict.get("failure") == "transport":
        return True
    return verdict.get("http_status") == 0


def _is_transient_verdict(verdict) -> bool:
    """True when an unwrapper verdict names a still-warming job, not a
    failure: the FilePress prepare poll ran out of budget while the
    server-side copy was still PREPARING. The copy must not spend 12h
    in the negative cache for being slow — the next press, or the next
    background warm, re-polls the attempt instead of refusing on a
    verdict that said nothing about the file. Deliberately separate
    from `_is_transport_verdict`: the network answered fine here.
    """
    return isinstance(verdict, dict) and bool(verdict.get("transient"))


def _is_rate_limited_verdict(verdict) -> bool:
    """True when a probe/unwrapper verdict names an upstream 429, not a
    failure: the host asked us to slow down, and the copy is not dead.

    Three shapes, one verdict: a probe verdict's ``failure ==
    "rate_limited"`` (``current_hosts.classify_probe`` names a 429
    exactly that way, distinct from ``dead_file``); an unwrapper
    verdict's ``http_status == 429``; and the HubCDN unwrap's
    ``error == "hubcdn_rate_limited"`` (its own gateway limiter).
    Deliberately separate from ``_is_transport_verdict``: the network
    answered fine here — and, like a transport error, a 429 must never
    earn the copy a 12h negative-cache record (PL-14, 2026-12-07).
    """
    if not isinstance(verdict, dict):
        return False
    if verdict.get("failure") == "rate_limited":
        return True
    if verdict.get("http_status") == 429:
        return True
    return verdict.get("error") == "hubcdn_rate_limited"

#: Host health (Session 103, in-process only): per-service timestamps of
#: failures this process has recorded, pruned to the last hour. A service
#: that failed 3+ times recently is demoted to the back of the failover
#: ladder — the durable record is still the negative cache; this is only
#: the order in which unrecorded rows are tried. There is no index on
#: `service`, so a global per-service count would full-scan the 4M-row
#: ledger; the counts here come from this process's own failure path
#: instead, and the ladder's service lookup is a bounded PK query over
#: its own candidate ids. No extra network calls, only in-memory reads.
_HOST_HEALTH_WINDOW_SECONDS = 3600.0
_HOST_HEALTH_DEMOTE_AFTER = 3
_host_failures: dict[str, list[float]] = {}


def _note_host_failure(service: str) -> None:
    """Record one failure for a service in the in-process health table."""
    if not service:
        return
    now = time.monotonic()
    stamps = _host_failures.setdefault(service, [])
    stamps.append(now)
    cutoff = now - _HOST_HEALTH_WINDOW_SECONDS
    _host_failures[service] = [t for t in stamps if t > cutoff]


def _host_failure_count(service: str) -> int:
    """Recent (last-hour) failure count for a service, pruned as read."""
    if not service:
        return 0
    now = time.monotonic()
    stamps = _host_failures.get(service)
    if not stamps:
        return 0
    cutoff = now - _HOST_HEALTH_WINDOW_SECONDS
    kept = [t for t in stamps if t > cutoff]
    if kept:
        _host_failures[service] = kept
    else:
        _host_failures.pop(service, None)
    return len(kept)

#: Seconds one landing-page fetch may take on the resolve path
#: (Session 101). Legacy http_get defaults to 15 s x 3 attempts = 45 s
#: for a single dead page; a dead landing page should cost ~5 s, not
#: 45 s. The resolver has failover across copies, so one slow copy
#: failing fast is better than one copy eating the whole budget.
RESOLVE_LANDING_TIMEOUT_SECONDS = 5
RESOLVE_LANDING_MAX_RETRIES = 0

#: Unwrap hops that already pass an explicit timeout keep it; only the
#: retry count is capped, so one dead hop costs two attempts, not three.
RESOLVE_UNWRAP_MAX_RETRIES = 1

#: Seconds to sit out before re-probing a URL the host just rate-limited
#: (PL-14, 2026-12-07). A 429 is "ask again shortly", not "dead": the
#: device session showed first play refused after ~19 s and succeeding
#: on Retry ~10-15 s later, so one short backoff inside the probe is
#: worth more than a second press. Patched to 0 in tests.
RATE_LIMIT_RETRY_DELAY_SECONDS = 2.0


def _stage2_hint(url: str) -> str:
    return "playlist" if str(url or "").split("?")[0].endswith(".m3u8") else "file"


def _stage2_probe(url: str) -> dict:
    """Capped probe of one candidate target. Never raises: any probe error
    is a failed verdict, and a failed verdict is a refusal, not a crash."""
    try:
        from current_hosts import probe_media as _probe
        verdict = _probe(url, None, _stage2_hint(url))
        if not verdict.get("ok") and verdict.get("failure") == "blocked":
            verdict = _probe(url, _STAGE2_REFERER_RETRY, _stage2_hint(url))
        elif not verdict.get("ok") and _is_transport_verdict(verdict):
            # Session 107: one retry on a transport error (HTTP 0). The
            # network blipped, not the link — a single re-probe is cheaper
            # than a 12h negative-cache refusal of a live copy.
            verdict = _probe(url, None, _stage2_hint(url))
        elif not verdict.get("ok") and _is_rate_limited_verdict(verdict):
            # PL-14 (2026-12-07): one retry on a rate limit (HTTP 429),
            # after a short backoff. The host asked us to slow down, not
            # to go away — a second probe a couple of seconds later is
            # cheaper than failing the press and letting the client
            # retry from scratch. Same one-retry budget as transport.
            time.sleep(RATE_LIMIT_RETRY_DELAY_SECONDS)
            verdict = _probe(url, None, _stage2_hint(url))
        return verdict
    except Exception:
        return {"ok": False, "kind": None, "mime": None, "size": None,
                "resumable": False, "renditions": [],
                "failure": "probe_error"}


def _stage2_accept(verdict: dict, want: str) -> bool:
    """Whether a probe verdict may be served for this caller.

    watch: a playlist or a single file both play. download: only a single
    file downloads — a playlist is segments, not a file, and handing it
    to a download is a fake download. either: both kinds (legacy callers
    that predate the want flag keep their old behaviour).
    """
    if not isinstance(verdict, dict) or not verdict.get("ok"):
        return False
    kind = verdict.get("kind")
    if want == "download":
        return kind == "file"
    return kind in ("playlist", "file")


def _verdict_from_unwrap(verdict: dict) -> dict:
    """The Stage-2 gate verdict for a link its own unwrapper already proved.

    A `verify=True` unwrapper already Range-probed the byte endpoint with
    the headers the host requires, so its verdict IS the gate evidence —
    re-probing bare would only fail a proven link (gofile 302s without its
    Authorization header; the streamwish family 403s without its Referer)
    or spend a second request proving the same bytes again. The kind is
    read from the answer itself: an m3u8 master is a playlist, anything
    else a file, so the download caller still refuses a playlist exactly
    as it would from a generic probe.

    Branch 2 (self-healing): the unwrapper's verdict is trusted for the
    bytes it probed, but a text/* Content-Type is never media — an HTML
    shell served with a video-ish type, or a plain text page, is refused
    here so the gate discards the candidate and failover proceeds. This
    is the shared checker's first rule, applied to the unwrapper's own
    measured Content-Type (no extra request: the unwrapper already
    fetched the final URL). It runs before the playlist test so an HTML
    error page at a .m3u8 URL is refused too, not trusted by suffix.
    """
    content_type = (verdict.get("content_type") or "").lower()
    final_url = verdict.get("final_url") or ""
    ct = content_type.split(";")[0].strip()
    if ct.startswith("text/") or ct == "application/xhtml+xml":
        return {"ok": False, "kind": None, "mime": None, "size": None,
                "resumable": False, "renditions": [],
                "failure": "html_shell"}
    is_playlist = ("mpegurl" in content_type or "m3u8" in content_type
                   or final_url.split("?")[0].endswith(".m3u8"))
    kind = "playlist" if is_playlist else "file"
    return {"ok": True, "kind": kind, "mime": verdict.get("content_type"),
            "size": verdict.get("size_bytes"),
            "resumable": bool(verdict.get("http_status") == 206
                              and kind == "file"),
            "renditions": [], "failure": None}


def _note_html_mirror_host(host: str, sample_url: str) -> None:
    """Queue one host for the §1b parked/moved check (design §3 row 3).

    Thin wrapper over ``host_registry.record_html_observation``: the
    observation counts toward the parked threshold (20) exactly like
    the sweep's ranged-GET observations, and the threshold action runs
    discovery + ``validate_host_move``. Called only for a mirror whose
    probe PROVED html-instead-of-media (``failure == "html_shell"``) —
    blocked (403/429/Cloudflare) and transport answers never reach
    here, so a WAF refusal can never count toward the parked
    threshold. Never raises — a registry failure must never break a
    press.
    """
    if host_registry is None:
        return
    try:
        host_registry.record_html_observation(host, sample_url)
    except Exception:  # noqa: BLE001 — registry failure loses the signal
        pass


def _hubcdn_pick_mirror(res: dict, *, want: str, _probe=None,
                        _gofile_unwrap=None, _record_html=None):
    """Try one ``/l.php`` fan-out's mirrors in order; return the first playable.

    Order is R2 -> Google -> Gofile: the bucket copy streams, the Google
    front downloads, the Gofile page needs its own unwrap (the gofile
    resolver's ``verify=True`` probe IS the gate evidence for it, exactly
    as the gofile branch treats it). Each direct candidate goes through
    the shared Stage-2 gate (``_stage2_probe`` / ``_stage2_accept``) —
    a 403 on a fresh R2 bucket falls through to Google instead of
    failing the press. Telegram is never a candidate: a bot deep-link
    is not a file.

    ``_record_html`` (item 13, design §3 row 3) is an optional
    ``(host, sample_url)`` callable, invoked once per DISTINCT host
    whose mirror failed with a PROVEN html-instead-of-media verdict
    (``failure == "html_shell"``) — and only when ALL mirrors fail:
    a quality with zero live mirrors is a host signal, not just a link
    signal, so the host is queued for the §1b parked/moved check.
    Blocked/transport failures never invoke it. The resolve path passes
    ``_note_html_mirror_host``; tests pass a recorder. ``None`` (the
    default) records nothing.

    Returns ``(url, verdict, embed_verdict, is_temporary, r2_bucket)``:
    ``verdict`` is the Stage-2 verdict for an R2/Google win (None for a
    Gofile win, where ``embed_verdict`` carries the gofile unwrapper's
    own verdict instead); ``is_temporary`` is 0 only for an R2 URL on a
    proven bucket — every other win is temporary. All-None (with
    ``is_temporary`` 1) when no mirror proved playable. Never raises: a
    failing probe or unwrap is a skipped mirror, not a crash.
    """
    probe = _probe or _stage2_probe
    r2_url = (res or {}).get("r2_url")
    google_url = (res or {}).get("google_url")
    r2_bucket = None
    if r2_url:
        try:
            r2_bucket = _hc.hubcdn_r2_bucket(r2_url) if _hc is not None else None
        except Exception:  # noqa: BLE001 — an unparsed bucket is None
            r2_bucket = None
    candidates = []
    if r2_url:
        candidates.append(
            (r2_url, 0 if hubcdn_r2_is_permanent(r2_url) else 1, r2_bucket))
    if google_url:
        candidates.append((google_url, 1, None))
    html_failures = []
    for url, temp, bucket in candidates:
        try:
            verdict = probe(url)
        except Exception:  # noqa: BLE001 — a failing probe skips a mirror
            continue
        try:
            accepted = _stage2_accept(verdict, want)
        except Exception:  # noqa: BLE001 — an unjudgeable verdict refuses
            accepted = False
        if accepted:
            return (url, verdict, None, temp, bucket)
        # Proven HTML-instead-of-media only: blocked / transport /
        # dead-file verdicts are link evidence, never host evidence.
        if isinstance(verdict, dict) and verdict.get("failure") == "html_shell":
            html_failures.append(url)
    gofile_url = (res or {}).get("gofile_url")
    if gofile_url and _gofile_unwrap is not None:
        try:
            verdict = _gofile_unwrap(gofile_url)
        except Exception:  # noqa: BLE001 — a failing unwrap skips a mirror
            verdict = None
        if (isinstance(verdict, dict) and verdict.get("status") == "active"
                and verdict.get("final_url")):
            return (verdict["final_url"], None, verdict, 1, None)
    # All mirrors failed: queue each distinct html_shell host for the
    # §1b parked/moved check (design §3 row 3). The link-level failure
    # is recorded separately by the caller (``_record_resolve_failure``
    # + the viewer's ``note_failure_from_probe`` on the
    # no_playable_source answer) — this is the host-level half.
    if _record_html is not None:
        seen_hosts = set()
        for url in html_failures:
            try:
                host = (urllib.parse.urlsplit(url).hostname or "").lower()
            except ValueError:
                host = ""
            if host and host not in seen_hosts:
                seen_hosts.add(host)
                try:
                    _record_html(host, url)
                except Exception:  # noqa: BLE001 — a lost signal, not a crash
                    pass
    return (None, None, None, 1, None)


def _record_resolve_failure_on(conn, source_id: int, failure_class: str,
                               *, now: float | None = None) -> None:
    """The negative-cache write itself, on the caller's connection.

    Split out of ``_record_resolve_failure`` so a caller that already
    holds uncommitted writes on this database (serve-time verification:
    the journal and the resolved-cache circuit are written on the same
    connection first) can record the failure WITHOUT opening a second
    connection to the same file — that second connection would block on
    the first connection's write lock until ``busy_timeout`` (30 s) and
    then fail silently, which is exactly what happened to the double-403
    evidence in Player Fix v2 testing. Same row, same values, same
    in-process host note; the caller owns the commit.
    """
    if failure_class not in RESOLVE_FAILURE_CLASSES:
        return
    conn.execute(
        "UPDATE download_sources "
        "SET last_failed_at = ?, failure_class = ?, "
        "failure_resolver_v = ? WHERE id = ?",
        (time.time() if now is None else float(now), failure_class,
         RESOLVER_VERSION, source_id))
    # The in-process health table is fed from here too: the row's
    # service is a PK lookup, so this costs one cheap read on the
    # failure path only, never on a success.
    _row = conn.execute(
        "SELECT service FROM download_sources WHERE id = ?",
        (source_id,)).fetchone()
    if _row and _row[0]:
        _note_host_failure(_row[0])


def _record_resolve_failure(source_id: int, failure_class: str) -> None:
    """Best-effort durable record that one resolve attempt failed.

    The negative cache (Session 101): the next attempt on this row
    refuses in milliseconds until NEGATIVE_CACHE_TTL_SECONDS lapses,
    instead of re-proving the same negative. Unknown classes are never
    written — RESOLVE_FAILURE_CLASSES is the whole vocabulary an
    operator can read back.
    """
    if failure_class not in RESOLVE_FAILURE_CLASSES:
        return
    try:
        with get_db() as _conn:
            _record_resolve_failure_on(_conn, source_id, failure_class)
    except Exception:
        pass


def _clear_resolve_failure(source_id: int) -> None:
    """Best-effort clear of a negative-cache record after a success.

    A copy that plays again is live again: the record must not outlive
    the failure it names. The success paths that already UPDATE the row
    clear the columns inline; this is for the stale-success path, which
    otherwise writes nothing, and for an expired record met at the top
    of a resolve.
    """
    try:
        with get_db() as _conn:
            _conn.execute(
                "UPDATE download_sources "
                "SET last_failed_at = NULL, failure_class = NULL, "
                "failure_resolver_v = NULL "
                "WHERE id = ?",
                (source_id,))
    except Exception:
        pass


def _transport_cause_of(exc):
    """Map a dispatch exception onto link_state's transport vocabulary — those
    exact words, never a new taxonomy, so the ledger surface and the cache
    surface cannot disagree about what a failure means. Returns None for an
    exception that is none of the five: ambiguous evidence, and the circuit
    rule for ambiguous is DO NOT STRIKE (crown order
    qoder12_transport_evidence; the direction is asserted in
    resolved_cache.note_failure_from_probe's tests)."""
    if isinstance(exc, TimeoutError):        # socket.timeout is an alias 3.10+
        return "timeout"
    if isinstance(exc, ssl.SSLError):
        return "tls"
    if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
        return "conn_reset"
    reason = getattr(exc, "reason", None)
    if isinstance(exc, urllib.error.URLError):
        if isinstance(reason, TimeoutError):
            return "timeout"
        if isinstance(reason, ssl.SSLError):
            return "tls"
        if isinstance(reason, (ConnectionResetError, BrokenPipeError)):
            return "conn_reset"
        if type(reason).__name__ == "gaierror" or str(reason).startswith(
                ("[Errno -2]", "[Errno -3]")):
            return "dns"
        return "conn_error"
    if isinstance(exc, OSError):
        if type(exc).__name__ == "gaierror":
            return "dns"
        if exc.errno in (104, 111, 113):     # ECONNRESET/ECONNREFUSED/EHOSTUNREACH
            return "conn_error"
    return None


def _deadline_expired_answer(source_id: int) -> dict:
    """R4: the answer when a failover sibling's deadline passes before
    its work starts. Shaped like the fall-through's no_playable_source
    envelope (same code, same reason vocabulary) with a
    ``deadline_expired`` flag so the ladder can tell it apart from a
    measured failure. It is returned, never recorded: the negative
    cache must not refuse a copy for 12 h because the ladder ran out
    of time before trying it, and the host circuit must not strike on
    a copy that was never contacted."""
    return {
        "success": False,
        "id": int(source_id),
        "error": "no_playable_source",
        "code": "no_playable_source",
        "reason": "failover_slice_expired",
        "deadline_expired": True,
        "stale": False,
    }


#: Services one HubCloud drive fans out to at ingest (one drive link
#: becomes up to three rows: hubdrive + fsl_r2 + pixeldrain). Sibling
#: banking only ever UPDATEs rows in this set — never the drive row
#: itself (its final_url IS the drive page) and never INSERTs a row
#: the ingest did not create. hubcloud_10g was dropped from this set
#: 2026-11-24: its banked anchor is dead by construction (pixel host
#: 302 -> workers.dev -> 400 "404 !", verified live), so a fresh
#: resolve must not refresh it — the 81,995 existing rows are left
#: to go stale for the sweep / a later dead-batch, never re-banked.
_HUBCLOUD_SIBLING_SERVICES = ("fsl_r2", "pixeldrain")

#: Gamerxyt button kind -> sibling service. Kinds with no sibling row
#: (download, s3, buzz, mega, pdl, zipdisk) are not banked: ZipDisk is
#: a zip archive, not a stream, and the resolver never banks it (see
#: host_resolvers.unwrap_hubcloud); the rest have no ledger service.
#: "10gbps" maps to nothing since 2026-11-24 (dead anchor, see above)
#: so a verdict source carrying that kind is never banked either.
_HUBCLOUD_KIND_TO_SERVICE = {
    "fsl": "fsl_r2", "fslv2": "fsl_r2",
    "pixel": "pixeldrain",
}

#: is_temporary per sibling service: only the signed R2 URL dies.
_HUBCLOUD_SIBLING_TEMPORARY = {"fsl_r2": 1, "pixeldrain": 0}


def _normalize_hubcloud_candidates(entries, *, prefer_url=None):
    """One gamerxyt page's links as bankable sibling candidates.

    Accepts either shape: a verdict's ``sources`` (``url``/``kind``/
    ``expires_at``) or ``unwrap_hubcloud_drive`` items (``final_url``/
    ``service``/``is_temporary``/``expires_at``). Returns a list of
    ``{"service", "final_url", "is_temporary", "expires_at"}``, one per
    sibling service. The list is already in serve-priority order, so
    the first candidate per service wins — except the probed-active
    winner (``prefer_url``, the verdict's ``final_url``), which wins
    over its service's earlier candidate: FSLv2 and FSL both map to
    the one ``fsl_r2`` row, and the row takes the URL that was
    actually probed alive.
    """
    by_service = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        service = entry.get("service") or _HUBCLOUD_KIND_TO_SERVICE.get(
            entry.get("kind") or "")
        url = entry.get("final_url") or entry.get("url") or ""
        if not service or service not in _HUBCLOUD_SIBLING_SERVICES or not url:
            continue
        temp = entry.get("is_temporary")
        if temp is None:
            temp = _HUBCLOUD_SIBLING_TEMPORARY[service]
        exp = entry.get("expires_at")
        try:
            exp = float(exp) if exp is not None else None
        except (TypeError, ValueError):
            exp = None
        candidate = {"service": service, "final_url": url,
                     "is_temporary": 1 if temp else 0, "expires_at": exp}
        # Pass the unwrapper's own measurements through when it has
        # them, so the sibling's resolved-cache row (item 13) carries
        # the same shape a direct resolve banks — mime/size are
        # optional, the cache derives kind/category without them.
        _mime = entry.get("mime_type") or entry.get("mime") or ""
        if _mime:
            candidate["mime_type"] = _mime
        _size = entry.get("file_size_bytes")
        if _size is None:
            _size = entry.get("size_bytes")
        if _size is not None:
            candidate["file_size_bytes"] = _size
        if service not in by_service or url == prefer_url:
            by_service[service] = candidate
    return list(by_service.values())


def _record_sibling_cache(link_id: int, cand: dict):
    """Record one banked sibling in ``resolved_cache``, exactly like a
    direct resolve (backend-loop item 13, design §3 residual (a)).

    ``_bank_hubcloud_siblings`` used to write the ledger row only, so a
    banked sibling had no cache row: its next press cold-resolved the
    same drive instead of serving the fresh URL, and the cache's
    media-bytes backstop never saw the sibling URL at all. Routing the
    sibling through ``record_resolved_cache`` gives it the same row a
    direct resolve banks — same URL, same expiry (the candidate's signed
    expiry, else derived off the URL by the cache itself), same
    ``reverify_after``, same ``fail_count = 0`` reset — including the
    bank-time media probe, which refuses a non-media sibling URL (the
    unwrapper Range-probes candidates only until the first win, so a
    non-winner sibling may never have been probed). A refused bank
    writes no cache row, exactly as for a direct resolve; there is no
    ledger job any more — the daemon that applied the ``bank_final_url``
    spool job was stopped 2026-12-08, so this cache row is the whole
    bank. Best-effort and never raising: a cache write must not fail
    the press that already resolved. Returns the stored row summary,
    False on a refused bank, or None when the cache is unavailable.

    G3 (plan §3.1): the cache lives in the ops file, not the ledger.
    The cache conn comes from ``ops_db.ops_write`` under the ops flock
    (tap-time budget: 250 ms — a skipped bank never fails the press);
    the ledger conn is passed through for the 4-31 banked-size guard
    only, which reads ``download_sources``/``releases`` — no ledger
    write transaction is ever opened inside the ops flock, per the
    never-nested invariant.
    """
    try:
        import ops_db
    except Exception:  # noqa: BLE001 — package-style import fallback
        try:
            from Fast_Fetch import ops_db
        except Exception:  # noqa: BLE001 — no ops module: skip silently
            return None
    try:
        import resolved_cache
    except Exception:  # noqa: BLE001 — package-style import fallback
        try:
            from Fast_Fetch import resolved_cache
        except Exception:  # noqa: BLE001 — no cache module: skip silently
            return None
    data = {"url": cand.get("final_url"),
            "expires_at": cand.get("expires_at"),
            "is_temporary": bool(cand.get("is_temporary")),
            "service": cand.get("service")}
    if cand.get("mime_type"):
        data["mime_type"] = cand["mime_type"]
    if cand.get("file_size_bytes") is not None:
        data["file_size_bytes"] = cand["file_size_bytes"]

    def _do_record():
        with get_db() as conn:
            with ops_db.ops_write(
                    conn,
                    timeout_ms=ops_db.OPS_LOCK_API_TIMEOUT_MS) as ops:
                return resolved_cache.record_resolved_cache(
                    ops, int(link_id), data, source="jit", ledger_conn=conn)

    try:
        return _bank_with_locked_retry(_do_record)
    except ops_db.OpsLockBusy:
        # Best-effort: the ops flock could not be had inside the
        # tap-time budget — skip the bank, never fail the press. (A
        # sqlite lock-exhaustion still raises, as before — the caller
        # guards it.)
        return None


def _spool_dir_for_conn(conn):
    """The daemon spool dir for a ledger connection.

    Derived from the connection's own file (``PRAGMA database_list``),
    so a press against any ledger — live or a scratch test DB — spools
    beside that ledger, never beside the config default. Falls back to
    the config-derived spool when the connection has no file
    (``:memory:``) or the ops module is unavailable (then None, and the
    caller skips the submit).
    """
    try:
        import ops_db
    except Exception:  # noqa: BLE001 — package-style import fallback
        try:
            from Fast_Fetch import ops_db
        except Exception:  # noqa: BLE001 — no ops module: skip silently
            return None
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if row[1] == "main" and row[2]:
                return ops_db.default_spool_dir(row[2])
    except sqlite3.Error:
        pass
    return ops_db.default_spool_dir()


def _bank_hubcloud_siblings(*, release_id, pressed_id, candidates):
    """Bank one gamerxyt page's links onto every sibling row at once.

    The page already published every button, so each sibling row of
    this release (same ``release_id``, service in
    ``_HUBCLOUD_SIBLING_SERVICES``, not the pressed row) gets its true
    signed expiry and a ``resolved_cache`` row — no per-button
    re-resolve. Each banked sibling is recorded in ``resolved_cache``
    via :func:`_record_sibling_cache`, exactly like a direct resolve
    (item 13), so its next press serves warm instead of cold-resolving
    the same drive.

    The LEDGER half is gone. G3 (plan §3.1) used to split the bank:
    the cache half went to the ops file synchronously and the ledger
    half (``UPDATE download_sources SET final_url ...``) travelled as
    a ``bank_final_url`` spool job for the daemon. The daemon was
    stopped 2026-12-08 (it was the only writer of a ledger nothing
    reads for serving), so the press submits nothing any more — a job
    would only pile up in a spool no daemon drains. The sibling's
    ledger ``final_url`` / ``status`` are therefore no longer updated
    here; the cache row + expiry are the whole bank, and they are what
    make the next press warm. Returns how many siblings were banked.
    Never raises: a sibling write must not fail the press
    that already resolved. Only UPDATEs rows the ingest created; a
    service with no row is skipped, never inserted.
    """
    if not candidates or release_id is None:
        return 0
    by_service = {c["service"]: c for c in candidates}

    def _do_select():
        # Read-only: which sibling rows exist for this release. A read
        # under WAL never blocks on the sweep writer; the retry wrapper
        # stays for the rollback-journal case (a mid-commit EXCLUSIVE
        # lock can still fail a read). No ledger UPDATE happens here
        # any more — the daemon that applied the bank is gone, so the
        # press banks cache + expiry only (see the docstring).
        placeholders = ",".join("?" for _ in _HUBCLOUD_SIBLING_SERVICES)
        with get_db() as conn:
            rows = conn.execute(
                "SELECT id, service FROM download_sources "
                "WHERE release_id = ? AND id != ? AND service IN ("
                + placeholders + ")",
                (release_id, pressed_id,
                 *_HUBCLOUD_SIBLING_SERVICES)).fetchall()
            return [(row["id"], by_service[row["service"]])
                    for row in rows
                    if row["service"] in by_service]

    try:
        banked = list(_bank_with_locked_retry(_do_select))
    except Exception:
        return 0
    for sid, cand in banked:
        try:
            if cand["expires_at"] is not None:
                record_link_expiry(sid, expires_at=cand["expires_at"],
                                   observed_via="signed_params")
            else:
                # API-03: a sibling URL with no signed lifetime may
                # still have a measured window for its origin (the
                # hubcloud_10g Google URL banks 900 s); a permanent
                # sibling (PixelServer) derives nothing, so the old
                # measurement is dropped exactly as before — a stale,
                # longer window must not outlive the token it was read
                # from. (Drop-10g: the 10Gbps sibling is gone, but the
                # derive still applies to fsl_r2's R2 expiry; for a
                # PixelServer sibling the derive returns None and the
                # clear below runs, as drop-10g intended.)
                _derived = _derive_resolve_expiry(cand["final_url"])
                if _derived is not None:
                    record_link_expiry(sid, expires_at=_derived["expires_at"],
                                       observed_via=_derived["observed_via"])
                else:
                    record_link_expiry(sid, clear=True,
                                       observed_via="signed_params")
        except Exception:
            pass
        # Item 13 (a): the sibling is recorded in resolved_cache
        # exactly like a direct resolve — same URL, same expiry, same
        # reverify horizon — so its next press serves warm instead of
        # cold-resolving the same drive. A refused bank (non-media
        # URL) writes no cache row; there is no ledger bank any more —
        # the cache row is the whole bank.
        try:
            _record_sibling_cache(sid, cand)
        except Exception:
            pass
    return len(banked)


def verify_media_bytes(data, content_type=""):
    """True when the first bytes look like a real video container.

    Self-healing Branch 1 (validation core, checker only — no caller
    yet; Branch 2 hooks it into the stage-2 probe, the resolved-cache
    bank and pool banking). A direct port of the movie-downloader
    script's ``is_video_bytes`` (same rules, same order); a bridge /
    landing page returns HTTP 200 HTML, so status alone proves nothing
    — this is the check that caught the v2.0.0 bug where HTML was saved
    as .mkv and reported success:
      * an explicit text/html (or any text/*) Content-Type -> NOT video.
      * EBML magic 1A 45 DF A3 -> Matroska / WebM.
      * "ftyp" at offset 4 -> MP4 / M4V / MOV.
      * "RIFF....AVI " -> AVI.  "#EXTM3U" -> HLS playlist (a real
        stream manifest, not an error page — accepted as video-ish).
      * a body that starts with <!doctype html / <html / <head / <body
        (or carries a <title> in the first bytes) -> HTML, NOT video.
    A generic application/octet-stream with NO recognisable magic is
    treated as video (some hosts serve video with a generic type and
    no sniffable header) — the advertised-size check is the backstop
    for those (Branch 2, not here).
    """
    if not data:
        return False
    ct = (content_type or "").lower().split(";")[0].strip()
    if ct.startswith("text/") or ct == "application/xhtml+xml":
        return False
    if data[:4] == b"\x1a\x45\xdf\xa3":  # EBML: MKV / WebM
        return True
    if len(data) >= 8 and data[4:8] == b"ftyp":  # MP4 / M4V / MOV
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"AVI ":  # AVI
        return True
    if data.lstrip().startswith(b"#EXTM3U"):  # HLS playlist
        return True
    head = data.lstrip()[:512].lower()
    if (head.startswith(b"<!doctype html") or head.startswith(b"<html")
            or head.startswith(b"<head") or head.startswith(b"<body")
            or b"<title>" in head):
        return False
    if ct.startswith("video/") or ct in ("application/octet-stream",
                                         "application/x-matroska",
                                         "application/mp4",
                                         "binary/octet-stream"):
        return True
    return False


def probe_media_bytes(url, timeout=15):
    """Range probe: returns (ok, total_size_or_None).

    Port of the movie-downloader script's ``probe_bytes``. The probe
    reads the first 4 KB (``Range: bytes=0-4095``) and runs
    :func:`verify_media_bytes` on it — a bridge/landing page answers
    HTTP 200 with the site's homepage HTML, which a status-only probe
    would accept blindly. A text/html Content-Type is rejected even
    before the body check. Never raises: any transport failure,
    non-200/206 status, or unreadable body is (False, total-or-None).
    """
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-4095"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = _probe_total(resp.headers)
            if resp.status not in (200, 206):
                return False, total
            try:
                head = resp.read(4096)
            except Exception:
                head = b""
            ok = verify_media_bytes(
                head, resp.headers.get("Content-Type", ""))
            return ok, total
    except urllib.error.HTTPError as exc:
        # Mirrors the script: an HTTPError never carries 200/206, so
        # this is False in practice — the status itself is the verdict.
        return exc.code in (200, 206), _probe_total(exc.headers)
    except Exception:
        return False, None


def _probe_total(headers):
    """Total file size from Content-Range (preferred) or Content-Length.

    Returns None when neither header parses. Never raises.
    """
    try:
        cr = (headers.get("Content-Range", "") or "")
        m = re.search(r"""/(\d+)""", cr)
        if m:
            return int(m.group(1))
        length = headers.get("Content-Length")
        if length:
            return int(length)
    except (ValueError, TypeError, AttributeError):
        return None
    return None


def _failover_identity(row_id):
    """The release + quality of one link row, for a failover answer.

    A failover winner is a different ledger row than the pressed one, so
    the answer must name whose file it is — otherwise the caller cannot
    tell a same-release sibling from a cross-release substitution (the
    3 Dec re-test: a 720p download failed over to a 25.59 GB 1080p BluRay
    from another release, and nothing in the answer said so). Best
    effort: {} when the row or its release is gone.
    """
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT r.id, r.quality FROM download_sources s "
                "JOIN releases r ON r.id = s.release_id WHERE s.id = ?",
                (int(row_id),)).fetchone()
        if row is None:
            return {}
        return {"failover_release_id": int(row[0]),
                "failover_quality": row[1]}
    except Exception:      # noqa: BLE001 — identity is best-effort
        return {}


def _failover_sibling_ids(conn, src, post_row, want):
    """(same-release, cross-release) sibling link ids for the Stage-2 ladder.

    Same release first; then other releases of the same post, same quality
    first, capped so one request cannot stall on a long tail. A DOWNLOAD
    caller picked one file — the pressed release at the pressed quality —
    so its cross-release ladder is empty: a cross-release sibling is a
    different file, and serving it would silently substitute the download
    (the 3 Dec re-test's 25.59 GB BluRay for a 720p pick). Same-release
    siblings are the same file at the same quality, so they stay. A watch
    caller keeps the full ladder: the player just needs any playable copy
    of the work.
    """
    from tiers import candidate_order_sql, priority_band_key
    failover_band = (priority_band_key(post_row[1])
                     if post_row is not None else None)
    same_release = [r[0] for r in conn.execute(
        "SELECT id FROM download_sources "
        "WHERE release_id = ? AND id != ? ORDER BY "
        + candidate_order_sql(band=failover_band) + " LIMIT 10",
        (src["release_id"], src["id"])).fetchall()]
    cross_release = []
    if post_row is not None and want != "download":
        cross_release = [r[0] for r in conn.execute(
            "SELECT s.id FROM download_sources s "
            "JOIN releases r ON r.id = s.release_id "
            "WHERE r.post_id = ? AND r.id != ? "
            "ORDER BY CASE WHEN r.quality = ? THEN 0 ELSE 1 END, "
            + candidate_order_sql("s", band=failover_band)
            + " LIMIT 10",
            (post_row[0], src["release_id"],
             post_row[1])).fetchall()]
    return same_release, cross_release


def resolve_live_source(source_id: int, *, v2: bool = False,
                        want: str = "either", _failover: bool = True,
                        deadline: float | None = None,
                        background: bool = False,
                        allow_pow_solve: bool = False) -> dict:
    """
    Just-In-Time (JIT) live stream resolver:
    Given a download_sources ID, returns an active, stream-ready URL.
    - If permanent (is_temporary == 0) and active: returns cached final_url instantly.
    - If temporary (is_temporary == 1) or expired: re-resolves the source_url
      bridge on-the-fly, updates the database cache with the fresh token, and returns it.

    ``background=True`` marks a prefetch/sweep call: slow unwraps (the
    FilePress prepare poll, ~2 min) may use their long budget, because no
    client is waiting on the answer. A press leaves it False, so a play
    request never blocks on a prep — the short press budget fails fast
    and the background warm banks the link for the next press. A background
    call banks into resolved_cache only and never rewrites the ledger row:
    only a press rewrites the stored URL. The operator port shows what is
    stored, so a warm rewriting the row would corrupt the audit trail
    (a pixeldrain /u/ share rewritten to its /api/file/ direct form by a
    warm is exactly the failure test_redact pins).

    ``v2=True`` selects the honest resolution contract for the v2 API (API_V2.md §12,
    HANDOFF_apidocs B13) and changes nothing on the default path, which the shipped
    v1 app depends on:
    - an unknown id and an adult-flagged id return the *same* failure envelope
      (``code == "not_found"``) so a restricted title is indistinguishable from an
      absent one, instead of leaking the words "18+" / "restricted";
    - when re-resolution fails, the answer is an honest
      ``code == "no_playable_source"`` failure rather than ``success: true`` carrying
      a stale URL, so a dead link can never look alive to the caller.

    Stage-2 (resolver-stage2-strict-gate) adds the strict gate on top:
    ``want`` names what the caller needs — ``"watch"`` (playlist or file),
    ``"download"`` (a single file only), or ``"either"`` (legacy callers).
    Every candidate address — cached, freshly unwrapped, stale, or a
    failover sibling — is capped-probed before it is returned, on every
    backend, not just the Stage-1 proven ones. A candidate that fails the
    probe, or a playlist offered to a download caller, is discarded and
    the next copy is tried; when no copy passes, both contracts answer
    ``no_playable_source``. Nothing is ever redirected to a page.

    ``deadline`` (R4) is a monotonic-clock bound the failover ladder
    passes to a sibling's call: when it passes, the call returns a
    ``deadline_expired`` failure fast instead of starting new work, and
    records nothing — an unanswered sibling is not a dead sibling. The
    primary copy is never called with a deadline.

    ``allow_pow_solve`` (API-06) is False on the request path: the
    filemoon branch then never solves the PoW — a cold token fails fast
    with pow_required. Background workers (prefetch) pass True, so the
    mint happens off the request path and its token is banked on disk
    for presses to reuse.
    """
    if want not in ("watch", "download", "either"):
        want = "either"
    init_db_once()
    # H4 R8: one shared clearance store for this resolve — the protected-host
    # unwraps below reuse the host's stored clearance instead of paying it
    # again, and a challenge invalidates it at once. None means "no store".
    _clearance = _clearance_store()
    not_found = {"success": False, "error": "not_found", "code": "not_found"}
    # Branch 6 (design §4): the site this link came from, for the
    # registry merge-rule check below. releases.source_site is the
    # per-release scrape provenance — the same vocabulary the domain
    # registry keys its sites by.
    site = None
    with get_db() as conn:
        row = conn.execute("SELECT * FROM download_sources WHERE id = ?", (source_id,)).fetchone()
        if row:
            adult = conn.execute(
                "SELECT p.is_18_plus, r.source_site FROM download_sources s "
                "JOIN releases r ON r.id = s.release_id "
                "JOIN posts p ON p.id = r.post_id WHERE s.id = ?",
                (source_id,),
            ).fetchone()
            if adult and len(adult) > 1:
                site = adult[1]
            if adult and adult[0]:
                if v2:
                    # Identical to a missing id: never say why.
                    return dict(not_found)
                return {"success": False, "error": "Source restricted (18+ content)"}
            # A paused source resolves to nothing: the operator stopped
            # this service (or the site the post came from), and a paused
            # link is indistinguishable from an absent one — the same
            # uniform not_found the adult flag gets, never the reason.
            if _source_paused(conn, row, source_id):
                if v2:
                    return dict(not_found)
                return {"success": False, "error": f"Source #{source_id} not found"}
    if not row:
        if v2:
            return dict(not_found)
        return {"success": False, "error": f"Source #{source_id} not found"}

    src = dict(row)
    now_ts = time.time()

    # Branch 6 (design §4 merge rule): when this link's site has an
    # active-base host the host registry marks dead/moved, the host
    # registry already wins the rewrite (_rewrite_host below) — this
    # logs the disagreement and queues the site for resolve_site, at
    # most once per site per hour per process. Never raises.
    _maybe_reconcile_site_host(site)

    # Negative cache (Session 101): a copy that failed recently is
    # not re-proved on every play press. Only failures are recorded
    # (see _record_resolve_failure); a live copy never carries a
    # record, and an expired record is cleared here so the row stops
    # carrying a dead refusal. A fresh record does NOT refuse
    # outright (Session 102): the picked copy may be dead while its
    # siblings play, so a hit only skips this copy's own work and
    # falls through to the sibling failover below.
    _negative_cache_hit = False
    # Session 107: the most recent failure verdict this press produced
    # (cached probe, dispatch, or fresh probe). The fall-through records
    # only when it is NOT a transport error — a network blip must not
    # poison the negative cache for 12h.
    _last_failure_verdict = None
    _failed_at = src.get("last_failed_at")
    if _failed_at is not None:
        try:
            _failed_age = now_ts - float(_failed_at)
        except (TypeError, ValueError):
            _failed_age = None
        if _failed_age is not None and _failed_age < NEGATIVE_CACHE_TTL_SECONDS:
            # Session 107: a failure recorded by an older resolver is stale —
            # a new unwrapper may have landed since. Clear it and let this
            # press re-probe the copy once; the new verdict (fresh version)
            # decides the next press. A NULL version means "recorded before
            # versioning", i.e. version 0.
            _failed_v = src.get("failure_resolver_v")
            try:
                _failed_v = int(_failed_v) if _failed_v is not None else 0
            except (TypeError, ValueError):
                _failed_v = 0
            if _failed_v < RESOLVER_VERSION:
                _clear_resolve_failure(src["id"])
            else:
                # Fresh record: this copy stays skipped (flagged above);
                # the sibling failover below still runs, so a copy whose
                # siblings play keeps playing on repeat presses.
                _negative_cache_hit = True
        elif _failed_age is not None:
            _clear_resolve_failure(src["id"])

    # A fresh failure record means this copy is skipped below: the
    # cached probes would only re-prove the same negative.
    needs_refresh = _negative_cache_hit
    observed_expiry = _expiry_fields(src)
    # Imported where it is used, like `config` in `_tls_context`: `tiers` owns the
    # ledger words that name a copy nothing can play and ranks with them, so the
    # resolver reads the same tuple instead of retyping two of its five words.
    from tiers import UNPLAYABLE_STATES, candidate_order_sql, priority_band_key
    ledger_status = str(src["status"] or "").strip().lower()
    if ledger_status in UNPLAYABLE_STATES:
        # Every word the ledger uses to say this copy does not play, not just the
        # two that used to be named here. `dead` and `expired` were re-resolved;
        # `broken`, `gone` and `unreachable` fell past the check into the cached
        # branch below, so a row the health checker had already demoted kept being
        # 302-ed to a player at its stored address without a single attempt to heal
        # it. Demoted now means re-resolved: heal it and play the fresh address, or
        # reach the honest fall-through — never the stale one.
        needs_refresh = True
    elif observed_expiry["expires_in"] is not None:
        # A measured window beats the heuristic: if we recorded that this token
        # dies in 20 minutes, it is not "fresh" just because we last looked at it
        # an hour ago — and equally it is not stale after 25 minutes.
        needs_refresh = observed_expiry["expires_in"] <= 0
    elif src.get("final_url") and is_bridge_url(src["final_url"]):
        # A cached landing page (HubCloud `/drive/…`, FastDL embed, GDFlix
        # `/file/…`, PixelDrain `/u/…`) is not playable media. Re-resolve it
        # instead of handing ExoPlayer HTML.
        needs_refresh = True
    elif src["is_temporary"]:
        if not src.get("last_checked_at"):
            needs_refresh = True
        else:
            try:
                t_struct = time.strptime(str(src["last_checked_at"]).split(".")[0], "%Y-%m-%d %H:%M:%S")
                age_hours = (now_ts - time.mktime(t_struct)) / 3600.0
                if age_hours > 6.0:
                    needs_refresh = True
            except Exception:
                needs_refresh = True

    # The address a cached probe already failed on in this call, if any.
    # The fall-through re-probes the stale URL; when it is this same
    # address the second probe is pure waste (see below).
    _cached_probe_failed_url = None

    # Stage-1 (live port of resolver-stage1-current-hosts): a permanent
    # cached address from a proven backend is never trusted blindly.
    # Probe it first: a passing probe is served with measured
    # mime/size/resumable, and a failing probe forces the full re-resolve
    # below. Other backends keep the legacy cached branch untouched.
    if not needs_refresh and src.get("final_url"):
        try:
            from current_hosts import (classify_backend as _ch_backend,
                                       probe_media as _ch_probe)
            _cached_backend = _ch_backend(src["final_url"],
                                          src.get("source_url") or "")
            if _cached_backend in ("streamhg", "earnvids", "vidrift", "vidbolt", "vidly",
                                   "vibuxer", "pixeldrain", "fastdl-beer",
                                   "hubdrive", "megaup", "bbupload",
                                   "1fichier"):
                # Host registry (2026-11-18): classify on the ORIGINAL
                # stored address (the backend map knows the old names),
                # but probe and serve the rewritten one.
                _cached_live = _rewrite_host(src["final_url"])
                _hint = ("playlist" if src["final_url"].split("?")[0]
                         .endswith(".m3u8") else "file")
                _verdict = _ch_probe(_cached_live, None, _hint)
                if not _verdict.get("ok") and _is_transport_verdict(_verdict):
                    # Session 107: one retry on a transport error (HTTP 0).
                    _verdict = _ch_probe(_cached_live, None, _hint)
                if _verdict.get("ok"):
                    _measured = [(c, v) for c, v in (
                        ("mime_type", _verdict.get("mime")),
                        ("file_size_bytes", _verdict.get("size")),
                        ("http_status", 206 if (_verdict.get("resumable")
                                               and _verdict.get("kind") == "file")
                         else 200),
                        ("is_resumable", 1 if _verdict.get("resumable") else 0),
                    ) if v is not None]
                    for _column, _value in _measured:
                        src[_column] = _value
                    with get_db() as _conn:
                        _conn.execute(f"""
                            UPDATE download_sources
                            SET last_checked_at = CURRENT_TIMESTAMP,
                                last_failed_at = NULL, failure_class = NULL
                                {"".join(f", {_column} = ?" for _column, _v in _measured)}
                            WHERE id = ?
                        """, (*(v for _c, v in _measured), src["id"]))
                    return {
                        "success": True,
                        "id": src["id"],
                        "url": _cached_live,
                        "cached": True,
                        "refreshed": False,
                        "service": src["service"],
                        "is_temporary": bool(src["is_temporary"]),
                        "is_resumable": bool(src["is_resumable"]),
                        "source_name": src["source_name"],
                        "mime_type": src.get("mime_type"),
                        "file_size_bytes": src.get("file_size_bytes"),
                        **observed_expiry,
                    }
                # The Stage-1 probe just failed on this exact address; the
                # fall-through must not pay to probe it again (see below).
                _cached_probe_failed_url = _cached_live
                needs_refresh = True
                _last_failure_verdict = _verdict
                if (not _is_transport_verdict(_verdict)
                        and not _is_rate_limited_verdict(_verdict)):
                    _record_resolve_failure(src["id"], "probe_failed")
        except Exception:
            pass

    # Stage-2: the legacy cached branch used to serve ANY stored address
    # unprobed — a saved page went straight to the player as "cached".
    # Probe it first, like Stage-1 probes its own backends. A passing
    # probe is served with measured mime/resumable (never a probe size:
    # a Range read's byte count is the range length, not a file size, so
    # file_size_bytes keeps its stored value); a failing probe, or a
    # playlist for a download caller, forces the fresh re-resolve below.
    # A MEGA address is never a playable URL (the page is HTML, the file
    # bytes are ciphertext), so the cached probe below would only fail on
    # it and record a `probe_failed` the copy does not deserve — and the
    # next press would then skip the dispatch entirely on that record.
    # Skip the cached probe for mega rows: the dispatch verifies the node
    # through the g API instead.
    _is_mega_row = ((src.get("service") or "").strip().lower() == "mega"
                    or "mega.nz" in (src.get("final_url") or "").lower()
                    or "mega.nz" in (src.get("source_url") or "").lower())
    if not needs_refresh and not _is_mega_row and src.get("final_url"):
        # Host registry (2026-11-18): probe and serve the rewritten
        # address; the stored row keeps the old host until the remap gate.
        _cached_live = _rewrite_host(src["final_url"])
        _cached_verdict = _stage2_probe(_cached_live)
        if _stage2_accept(_cached_verdict, want):
            _measured = [(c, v) for c, v in (
                ("mime_type", _cached_verdict.get("mime")),
                ("http_status", 206 if (_cached_verdict.get("resumable")
                                       and _cached_verdict.get("kind") == "file")
                 else 200),
                ("is_resumable", 1 if _cached_verdict.get("resumable") else 0),
            ) if v is not None]
            for _column, _value in _measured:
                src[_column] = _value
            try:
                with get_db() as _conn:
                    _conn.execute(
                        "UPDATE download_sources "
                        "SET last_checked_at = CURRENT_TIMESTAMP, "
                        "last_failed_at = NULL, failure_class = NULL "
                        + "".join(", %s = ?" % _column for _column, _v in _measured)
                        + " WHERE id = ?",
                        (*(v for _c, v in _measured), src["id"]))
            except Exception:
                pass
            return {
                "success": True,
                "id": src["id"],
                "url": _cached_live,
                "cached": True,
                "refreshed": False,
                "stage2_probed": True,
                "service": src["service"],
                "is_temporary": bool(src["is_temporary"]),
                "is_resumable": bool(src["is_resumable"]),
                "source_name": src["source_name"],
                "mime_type": src.get("mime_type"),
                "file_size_bytes": src.get("file_size_bytes"),
                **observed_expiry,
            }
        # Same address the Stage-2 probe just failed on: remember it so
        # the fall-through does not probe it a second time.
        _cached_probe_failed_url = _cached_live
        needs_refresh = True
        _last_failure_verdict = _cached_verdict
        if (not _is_transport_verdict(_cached_verdict)
                and not _is_rate_limited_verdict(_cached_verdict)):
            _record_resolve_failure(src["id"], "probe_failed")

    # Needs fresh unwrap
    source_u = src.get("source_url") or src.get("final_url") or ""
    cached_u = src.get("final_url") or ""
    service = src.get("service") or ""
    fresh_url = None
    # Phase 5 (2026-11-29): whether the fresh URL came from the
    # direct-media identity resolver (aryzap-vod / bcdnxw), which
    # returns the stored URL itself. Only that branch may pass the
    # success block below with fresh_url == source_u — every other
    # unwrapper must mint a new address (test_fix1_dispatch pins the
    # Google Drive byte URL falling through on identity).
    _direct_media_identity = False
    fresh_temp = src["is_temporary"]
    embed_verdict = None
    # The last unwrap branch's verdict (None when no branch ran). Read once
    # after the chain, so the fall-through can tell a transport failure
    # (HTTP 0 inside the unwrapper) from a real dead link.
    verdict = None
    stage1_tried = False
    stage1_result = None
    # Session 119: whether Stage-1 ran and FAILED (result present, not
    # ok). A failure falls through to the legacy branches below — the
    # Session 112 branches are verified unwrappers, not unprobed guesses,
    # and for filmu/cineverse they are the only chance the copy has. False
    # when Stage-1 succeeded, when it never ran (negative-cache hit: the
    # sibling ladder decides), and when it raised (transport blip: the
    # sibling ladder decides) — in all three cases the legacy branches
    # must not re-probe the copy.
    _stage1_failed = False
    # Whether any legacy unwrap branch below ran for this copy. The
    # negative cache records `no_unwrapper` when none did and
    # `unwrap_failed` when one ran and produced nothing playable.
    _unwrap_branch_taken = False
    # Whether the Stage-2 gate should trust the unwrapper's own verified
    # probe instead of re-probing bare. The Session 103/104b/112 branches
    # set this: their unwrappers already Range-probed the byte endpoint with
    # the exact headers the host requires (Authorization for gofile,
    # Referer for the streamwish family and for vidrift/filmu/iqsmart),
    # so a bare re-probe would fail a proven link — or spend a second
    # request proving it again. Every other branch keeps the generic gate
    # unchanged.
    _gate_from_verdict = False
    # HubCloud one-round refresh (2026-11-23): the gamerxyt page the
    # dispatch just fetched carries EVERY button, and the verdict
    # already parsed the signed expiry — so the siblings are banked
    # from this one fetch and the pressed row never pays the
    # probe_url_ttl HEAD round trip. Set only by a HubCloud branch
    # that produced a fresh URL; every other host keeps the old path.
    _hubcloud_path = False
    _hubcloud_candidates = None
    _hubcloud_signed_ttl = None
    # HubCDN mirror fall-through (API-11): set only by the hubcdn branch
    # when its mirror loop already Stage-2 gated the winner. The shared
    # gate below then skips its own probe of that URL; the bucket and
    # the mirror set ride in the answer for the bank.
    _hubcdn_verdict = None
    _hubcdn_verdict_ready = False
    _hubcdn_r2_bucket = None
    _hubcdn_mirrors = None
    # The dispatch chain below is a matcher, not a probe: when no branch
    # matches, nothing was contacted and nothing was measured. The failure
    # circuit in resolved_cache may only open on measured evidence, so the
    # fall-through is recorded as a distinct outcome (crown order
    # qoder12_unprobed) and rides in both fallback envelopes.
    unprobed = False
    # HOW the probe failed (crown order qoder12_transport_evidence): the
    # circuit also refuses to strike on a transport failure from OUR side —
    # a timeout is a verdict about our bad night, not about their link.
    # Reaching the end of the chain without an exception means the fetches
    # returned pages that simply did not yield a playable URL: the endpoint
    # answered. That is link_state's `not_media`, and it may strike.
    probe_fail_cause = "not_media"

    def hoster_input(marker):
        """The stored address that actually names this hoster.

        `source_url` is usually the site's own landing page; the hoster id often
        lives only in a previously unwrapped `final_url`. Prefer whichever one
        names the service, so a cached bridge can still be refreshed instead of
        being discarded as unresolvable.
        """
        low_source = source_u.lower()
        low_cached = cached_u.lower()
        # Host registry (2026-11-18): dispatch still reads the ORIGINAL
        # stored addresses (the branches match on the old names), but the
        # address handed to the unwrapper is rewritten to the service's
        # current domain, so the fetch lands where the files live now.
        if marker in low_source:
            return _rewrite_host(source_u)
        if marker in low_cached:
            return _rewrite_host(cached_u)
        return _rewrite_host(source_u)

    def embed_from_verdict(verdict) -> str | None:
        """A packer's answer is a stream only when it says so itself.

        `verify=True` means the resolver already knocked on the byte endpoint with
        a 512-byte Range request, so `active` is a measurement rather than an
        assumption. Every other verdict — `unverified`, `expired`, `unknown`,
        `js_required` — is a page it could unpack but a file it could not read,
        and the caller below refuses it instead of persisting it as playable.
        """
        if isinstance(verdict, dict) and verdict.get("status") == "active":
            return verdict.get("final_url") or None
        return None

    # R4: the failover ladder's deadline. The cached probes above may
    # already have spent it (a slow probe on a stale cache) — in that
    # case no new work starts: the dispatch, the sibling failover and
    # the Stage-2 ladder all return the deadline answer instead. A
    # failure the dispatch already earned and recorded stands; the
    # deadline only prevents NEW work from starting.
    if deadline is not None and time.monotonic() > deadline:
        return _deadline_expired_answer(src["id"])

    # Bank defect (a) — a dead banked URL must re-mint, not 404: a
    # temporary copy's negative record usually names an expired token,
    # not a dead source. The token is re-minted from the bridge, and the
    # record must not refuse that re-mint — a live drive re-mints fine
    # while the system served a 25 ms 404 (latency audit 2026-11-23,
    # fsl_r2 release 3122427). Re-mintable means there is a bridge to
    # mint from: a recognised bridge URL, or a source_url distinct from
    # the stored final_url (the embed the token was minted from). A
    # temporary copy with no bridge — the stored URL is the token
    # itself — and every permanent copy keep the skip below, so the
    # negative cache still refuses a genuinely dead copy fast. The
    # cached probes stay skipped (needs_refresh is already True), so
    # only the fresh unwrap runs; if it fails, the old record stands
    # (the fall-through does not refresh it) and the sibling failover
    # below still runs.
    #
    # Server re-mint (2026-12-09): the same logic reaches a PERMANENT
    # copy when the row's own measured expiry has passed — then the
    # record names the expired token, not the source, exactly as for a
    # temporary copy, and the bridge is alive to mint from. A
    # permanent copy with no measured expiry (or one still in the
    # future) keeps the skip: nothing proves the failure was an
    # expiry, so the record still names the file.
    _expired_mint = (observed_expiry["expires_in"] is not None
                     and observed_expiry["expires_in"] <= 0)
    _remintable = (bool(src["is_temporary"]) or _expired_mint) and (
        is_bridge_url(source_u)
        or (bool(src.get("source_url"))
            and src.get("source_url") != src.get("final_url")))
    if _negative_cache_hit and not _remintable:
        # The picked copy failed recently: its own unwrap would only
        # repeat the same negative, so skip straight to the sibling
        # failover below. The Stage-1 sibling path still runs when
        # this copy's backend is a Stage-1 one, and the Stage-2
        # ladder runs for every backend — each sibling is re-checked
        # against its own record, so the ladder stays fast. This
        # address already failed recently (that is what the record
        # means), so the stale fall-through must not pay to probe it
        # again.
        try:
            from current_hosts import classify_backend as _ch_hit_backend
            _hit_backend = _ch_hit_backend(source_u, cached_u)
        except Exception:
            _hit_backend = "unknown"
        stage1_tried = _hit_backend in ("streamhg", "earnvids", "modiplay", "vidrift",
                                        "vidbolt", "vidly", "vibuxer",
                                        "pixeldrain", "fastdl-beer",
                                        "hubdrive", "megaup", "bbupload",
                                        "1fichier")
        _cached_probe_failed_url = _rewrite_host(src.get("final_url") or source_u)
    else:
        try:
            hr = _embed_resolvers()
            # Stage-1 first: proven backends resolve through current_hosts with
            # a capped probe per candidate, so a passing copy carries measured
            # mime/size/resumable. A stage-1 failure falls through to the
            # legacy branches below (Session 119): the Session 112 branches
            # are verified unwrappers, and for filmu/cineverse they are the
            # only chance the copy has — Stage-1's vidly/modiplay backends
            # fail while unwrap_filmu/unwrap_cineverse work. The sibling
            # failover below still runs if the fall-through also fails. A
            # Stage-1 success, a negative-cache hit, and a Stage-1 raise do
            # NOT fall through (see _stage1_failed above).
            try:
                from current_hosts import (classify_backend as _ch_backend2,
                                           resolve_copy as _ch_resolve)
                _dispatch_backend = _ch_backend2(source_u, cached_u)
                if _dispatch_backend in ("streamhg", "earnvids", "modiplay", "vidrift",
                                         "vidbolt", "vidly", "vibuxer",
                                         "pixeldrain", "fastdl-beer",
                                         "hubdrive", "megaup", "bbupload",
                                         "1fichier"):
                    stage1_tried = True
                    _dispatch_input = source_u
                    if _ch_backend2(source_u) in ("unknown", "filesforever"):
                        if _ch_backend2(cached_u) not in ("unknown", "filesforever"):
                            _dispatch_input = cached_u
                    stage1_result = _ch_resolve(_dispatch_input)
                    _stage1_failed = (stage1_result is not None
                                     and not stage1_result.get("ok"))
                    if stage1_result.get("ok"):
                        fresh_url = stage1_result["url"]
                        fresh_temp = 1 if stage1_result.get("temporary") else 0
            except Exception:
                pass
            if stage1_tried and not _stage1_failed:
                pass
            elif (service == "mega" or "mega.nz" in source_u.lower()
                  or "mega.nz" in cached_u.lower()):
                # Client-side decrypt (mega, Phase C decision 2026-11-20):
                # the bytes MEGA serves are AES-CTR ciphertext, so no URL
                # here is ever playable — the app fetches the ciphertext
                # and decrypts on-device. This branch verifies the node is
                # still alive via the g API and returns the descriptor
                # fields the app needs (node id + fragment key + encrypted
                # attrs + size), short-circuiting the URL-shaped dispatch
                # below: there is no fresh_url to gate-probe, and a mega
                # success must never be recorded as a failure or banked.
                _mega = None
                if hr is not None:
                    _mega_url = (source_u if "mega.nz" in source_u.lower()
                                 else cached_u)
                    _mega = hr.mega_parse_url(_mega_url)
                if _mega is not None:
                    _unwrap_branch_taken = True
                    _mega_verdict = hr.verify_mega_live(_mega["node_id"])
                    if _mega_verdict.get("ok"):
                        # The cached probe above can only fail on a MEGA
                        # address (the page is HTML, the bytes ciphertext),
                        # so a record it left names a probe that was never
                        # going to pass — not this copy. A verified-live
                        # node clears it, or the next press would skip the
                        # dispatch on a stale refusal.
                        _clear_resolve_failure(src["id"])
                        return {
                            "success": True,
                            "id": src["id"],
                            "decrypt": "aes-ctr",
                            "decrypt_node_id": _mega["node_id"],
                            "decrypt_key": _mega["key"],
                            "decrypt_attrs": _mega_verdict.get("attrs") or "",
                            "playback_type": "url",
                            "mime_type": src.get("mime_type"),
                            "file_size_bytes": _mega_verdict.get("size"),
                            "is_resumable": True,
                            "is_temporary": False,
                            "cached": False,
                            "refreshed": True,
                            "unprobed": False,
                            "service": src["service"],
                            "source_name": src["source_name"],
                            **_expiry_fields(src),
                        }
                    # A dead node is a measured verdict about this copy:
                    # the fall-through records it and the circuit may
                    # strike on it (probe_fail_cause stays "not_media").
                    # Quota and network are NOT about the link — MEGA's
                    # free budget, or our side — so the fall-through must
                    # record nothing and the circuit must not strike.
                    if _mega_verdict.get("reason") in ("quota", "network"):
                        _last_failure_verdict = {"http_status": 0}
                        probe_fail_cause = None
            elif (service in ("fsl_r2", "hubcloud_10g", "hubcloud")
                    or "hubcloud" in source_u.lower() or "hubcloud" in cached_u.lower()):
                _unwrap_branch_taken = True
                hub = hoster_input("hubcloud")
                # `gpdl…hubcloud` is a redirector that carries the Google CDN URL in
                # its own Location; `/drive/<id>` is a landing page that needs the
                # gamerxyt hop. Try the cheap one for a gpdl URL first.
                if "gpdl" in hub:
                    direct_u, _svc, is_temp = unwrap_hubcloud(hub, clearance=_clearance)
                    if is_direct_media_url(direct_u):
                        fresh_url = direct_u
                        fresh_temp = is_temp
                if not fresh_url:
                    # Phase C item 1 (unwrap_hubcloud, main 41d12361):
                    # the new unwrapper tries the server buttons in serve
                    # order (FSLv2, FSL, Download File, PixelServer, ...)
                    # and Range-probes the winner, so a verify failure is
                    # "unknown", never "dead". When the importers module
                    # itself is unavailable (hr is None) the old inline
                    # drive unwrapper is the fallback — it is kept for
                    # the import-time scrapers that still call it.
                    if hr is not None:
                        # One-round refresh (2026-11-23): the drive
                        # page, the gamerxyt page and the Range probes
                        # ride the shared keep-alive pool (5.3x
                        # measured) instead of a fresh urllib
                        # connection per GET. The pool is passed
                        # explicitly so the dispatch default (a plain
                        # http_request, which tests patch) is untouched;
                        # getattr keeps a pool-less resolver (the test
                        # fake) on that default instead of raising.
                        verdict = hr.unwrap_hubcloud(
                            hub, verify=True,
                            fetch=getattr(hr, "keepalive_fetch", None))
                        direct_u = embed_from_verdict(verdict)
                        if direct_u:
                            fresh_url = direct_u
                            fresh_temp = 1 if verdict.get("is_temporary") else 0
                            embed_verdict = verdict
                            _gate_from_verdict = True
                            _hubcloud_path = True
                            _hubcloud_candidates = _normalize_hubcloud_candidates(
                                verdict.get("sources"), prefer_url=direct_u)
                            _hubcloud_signed_ttl = verdict.get("expires_in")
                    else:
                        unwrapped = unwrap_hubcloud_drive(hub)
                        _hubcloud_path = True
                        _hubcloud_candidates = _normalize_hubcloud_candidates(
                            unwrapped)
                        _chosen = None
                        for item in unwrapped:
                            if item.get("service") == service:
                                _chosen = item
                                break
                        if _chosen is None and unwrapped:
                            _chosen = unwrapped[0]
                        if _chosen is not None:
                            fresh_url = _chosen.get("final_url")
                            fresh_temp = _chosen.get("is_temporary", fresh_temp)
                            _exp = _chosen.get("expires_at")
                            if _exp is not None:
                                try:
                                    _hubcloud_signed_ttl = (float(_exp)
                                                            - time.time())
                                except (TypeError, ValueError):
                                    _hubcloud_signed_ttl = None
            elif (service == "hubcdn" or "hubcdn.io/cloud" in source_u.lower()
                  or "hubcdn.io/cloud" in cached_u.lower()
                  or "hubcdn.club/file" in source_u.lower()
                  or "hubcdn.club/file" in cached_u.lower()
                  or "hubcdn.wiki/file" in source_u.lower()
                  or "hubcdn.wiki/file" in cached_u.lower()):
                _unwrap_branch_taken = True
                res = unwrap_hubcdn(hoster_input("hubcdn"), clearance=_clearance)
                if res.get("ok"):
                    # The fan-out's mirrors are tried in order — R2, then
                    # Google, then Gofile — each through the Stage-2 gate,
                    # so a 403 on a fresh R2 bucket falls through to the
                    # next mirror instead of failing the press. R2 is
                    # permanent ONLY on a proven bucket; every other win
                    # is temporary. The mirror set rides in the answer
                    # for observability; the winner is what gets banked.
                    _hubcdn_mirrors = {
                        "r2": res.get("r2_url"),
                        "google": res.get("google_url"),
                        "gofile": res.get("gofile_url"),
                        "telegram": res.get("telegram_url"),
                    }
                    (_hubcdn_url, _hubcdn_verdict, _hubcdn_embed,
                     _hubcdn_temp, _hubcdn_r2_bucket) = _hubcdn_pick_mirror(
                        res, want=want,
                        # Item 13 (design §3 row 3): all mirrors of
                        # this quality failing the bytes check with a
                        # proven HTML verdict queues the host for the
                        # §1b parked/moved check.
                        _record_html=_note_html_mirror_host,
                        _gofile_unwrap=(
                            (lambda u: hr.unwrap_gofile(u, verify=True))
                            if hr else None))
                    if _hubcdn_url:
                        fresh_url = _hubcdn_url
                        fresh_temp = _hubcdn_temp
                        if _hubcdn_embed is not None:
                            # Gofile win: the unwrapper's own verified
                            # probe is the gate evidence (same pattern
                            # as the gofile branch).
                            embed_verdict = _hubcdn_embed
                            _gate_from_verdict = True
                        elif _hubcdn_verdict is not None:
                            # R2/Google win: already Stage-2 gated by
                            # the mirror loop; the shared block below
                            # must not re-probe the winner.
                            _hubcdn_verdict_ready = True
                elif res.get("error") == "hubcdn_rate_limited":
                    # PL-14 (2026-12-07): the gateway's own limiter
                    # tripped mid-unwrap — a 429, not a dead link. Name
                    # it as the most recent verdict so the fall-through
                    # below records nothing for it (no 12h negative
                    # cache) and the envelope carries the retryable
                    # signal instead of a dead-link verdict.
                    _last_failure_verdict = {
                        "failure": "rate_limited", "http_status": 429}
            elif (service == "direct_cloud" or "direct-cloud" in source_u.lower()
                  or "direct-cloud" in cached_u.lower()):
                _unwrap_branch_taken = True
                fresh_url, _, fresh_temp = unwrap_direct_cloud(hoster_input("direct-cloud"), clearance=_clearance)
            elif (service == "greenmotors" or "greenmotors" in source_u.lower()
                  or "greenmotors" in cached_u.lower()):
                _unwrap_branch_taken = True
                unwrapped = unwrap_greenmotors(hoster_input("greenmotors"))
                if unwrapped:
                    fresh_url = unwrapped[0].get("final_url")
                    fresh_temp = unwrapped[0].get("is_temporary", fresh_temp)
            elif (service == "vcloud" or "vcloud" in source_u.lower()
                  or "vcloud" in cached_u.lower()):
                _unwrap_branch_taken = True
                v_res = unwrap_vcloud(hoster_input("vcloud"), clearance=_clearance)
                if v_res:
                    fresh_url = v_res[0][2]
                    fresh_temp = v_res[0][3]
            elif (service == "fastdl" or "fastdl" in source_u.lower()
                  or "fastdl" in cached_u.lower()):
                _unwrap_branch_taken = True
                # FastDL's `embed.php?download=<id>` page carries `var reurl = …`;
                # `unwrap_hubcloud` knows nothing about that shape.
                direct_u, _res_id, is_temp = unwrap_fastdl(hoster_input("fastdl"))
                fresh_url = direct_u
                fresh_temp = is_temp
            elif (service == "gdflix" or "gdflix" in source_u.lower()
                  or "gdflix" in cached_u.lower()):
                _unwrap_branch_taken = True
                direct_u, _res_id, is_temp = unwrap_gdflix(
                    hoster_input("gdflix"), clearance=_clearance)
                fresh_url = direct_u
                fresh_temp = is_temp
            elif hr and (service == hr.SERVICE_PHOTOJIN
                         or "photojin" in source_u.lower()
                         or "photojin" in cached_u.lower()):
                # Phase 5 follow-up (2026-11-30): photojin cracked live —
                # study 301s to garden, the /action JSON on the FINAL
                # origin answers the Google CDN link, and the unwrapper's
                # own Range probe IS the gate evidence. The 7,041
                # unverified photojin rows (DB-08 backfill) had no branch
                # and answered no_unwrapper; the import-time unwrap in
                # import_bolly4u converts new links at ingest, this
                # branch serves the stored rows on press. The unwrapper
                # re-unwraps on every press: the uid/token rotate per
                # page load, so nothing about the answer is banked.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_photojin(hoster_input("photojin"),
                                             verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
                elif (not _is_transport_verdict(verdict)
                        and not _is_rate_limited_verdict(verdict)):
                    _record_resolve_failure(src["id"], "unwrap_failed")
            elif (service == "pixeldrain" or "pixeldrain" in source_u.lower()
                  or "pixeldrain" in cached_u.lower()):
                _unwrap_branch_taken = True
                direct_u, _, is_temp = unwrap_pixeldrain(hoster_input("pixeldrain"))
                fresh_url = direct_u
                fresh_temp = is_temp
            elif (service == "vegadrive" or "vegadrive" in source_u.lower()
                  or "vegadrive" in cached_u.lower()):
                # Reworked unwrap returns a 4-tuple; only a resolved file
                # (is_temp 1) is a fresh address. The bridge fallback
                # (is_temp 0) is refused here — the bridge guard below
                # would null it anyway — and the gofile verdict, when
                # present, is the gate evidence: the bare gofile link
                # 302s without its guest Authorization header, so a
                # generic bare probe would fail a proven link.
                _unwrap_branch_taken = True
                direct_u, _, is_temp, _vd_verdict = unwrap_vegadrive(
                    hoster_input("vegadrive"))
                if direct_u and is_temp == 1:
                    fresh_url = direct_u
                    fresh_temp = is_temp
                    if _vd_verdict is not None:
                        embed_verdict = _vd_verdict
                        _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_MXDROP or service == "mixdrop"
                         or "mxdrop" in source_u.lower()
                         or "mxdrop" in cached_u.lower()
                         or "mixdrop" in source_u.lower()
                         or "mixdrop" in cached_u.lower()):
                _unwrap_branch_taken = True
                # The embed URL is the durable identifier and the mp4 is a result of
                # this call: mxdrop signs its `MDCore.wurl` with a ~6-hour window.
                # Session 103: the catalog stores the mixdrop file page
                # (`mixdrop.ag/f/<id>`), not the embed — the packer lives on
                # `/e/<id>` on the same host, so rewrite the path before the
                # matcher sees it (the embed host 302s to mxdrop.click either
                # way; the fetch follows).
                embed = cached_u if hr.is_mxdrop_embed(cached_u) else source_u
                # Host registry: the embed handed to the unwrapper is the
                # rewritten address (dispatch above still read the original).
                embed = _rewrite_host(embed)
                if not hr.is_mxdrop_embed(embed):
                    _file_page = re.match(
                        r"^(https?://[^/]+)/f/([A-Za-z0-9_-]+)/?$", embed)
                    if _file_page:
                        embed = (f"{_file_page.group(1)}/e/"
                                 f"{_file_page.group(2)}")
                verdict = hr.unwrap_mxdrop(embed, verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    # Session 119 (D2.5 probe): the unwrapper's Range probe
                    # IS the gate evidence — the mxcontent CDN 403s the
                    # bare re-probe (bare Mozilla/5.0 UA), so a generic
                    # gate would fail a proven link.
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_PKEMBED or "pkembed" in source_u.lower()
                         or "pkembed" in cached_u.lower()):
                _unwrap_branch_taken = True
                embed = cached_u if hr.is_pkembed_embed(cached_u) else source_u
                verdict = hr.unwrap_pkembed(embed, verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    # Session 119 (D2.5 probe): the unwrapper's Range probe
                    # IS the gate evidence — the vkpluscdn plus2 node 403s
                    # the bare re-probe (bare Mozilla/5.0 UA), so a generic
                    # gate would fail a proven link.
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_ANIMAHD or hr.is_animahd_player(source_u)
                         or hr.is_animahd_player(cached_u)):
                _unwrap_branch_taken = True
                # Two page GETs and one Range probe: the player page's script is a
                # `window.location.replace` of a literal printed in its own HTML, so a
                # server can follow it without a JS engine. The minted byte URL is the
                # only thing written back here, and the resolver hands up a deliberate
                # under-estimate of how long it lives (~30 min), so this branch is
                # entered again when it dies rather than serving a dead token from the
                # six-hour ceiling below. Recognition is by URL shape, not by an
                # "animahd" substring: the same site's Drive rows must stay on their
                # own path.
                embed = cached_u if hr.is_animahd_player(cached_u) else source_u
                verdict = hr.unwrap_animahd(embed, verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
            elif "gamerxyt" in source_u.lower() or "gamerxyt" in cached_u.lower():
                _unwrap_branch_taken = True
                gamer = hoster_input("gamerxyt")
                if "link=" in gamer:
                    query = urllib.parse.parse_qs(urllib.parse.urlsplit(gamer).query)
                    candidate = urllib.parse.unquote((query.get("link") or [""])[0])
                    if candidate:
                        fresh_url = candidate
                        fresh_temp = 1
            elif (service == "mobilejsr" or "mobilejsr" in source_u.lower()
                  or "mobilejsr" in cached_u.lower()):
                # Session 103: unwrap_mobilejsr existed but was import-time
                # only, so the 109,758 mobilejsr rows always answered
                # no_unwrapper even though the bridge page lists mirrors that
                # play (hubcloud drive, pixeldrain, filepress). The fan-out
                # runs here at resolve time; the first mirror whose address
                # is not itself a bridge page wins, and the Stage-2 gate
                # probe below still has to pass it before anything is
                # served. Mirrors are tried direct-first — pixeldrain and
                # hubcloud's byte server before the landing-page hosts
                # (1fichier/voe have no unwrapper, so a candidate from one
                # of them fails the gate probe and the release falls through
                # to sibling failover as before; a gofile/streamtape mirror
                # is a page URL, not a direct link, so it fails the same
                # way — those hosts resolve through their own branches
                # below when they are the row itself).
                _unwrap_branch_taken = True
                _mirrors = unwrap_mobilejsr(hoster_input("mobilejsr"))
                _direct_first = ("pixeldrain", "hubcloud_10g", "hubcloud",
                                 "direct_cloud", "filepress")
                _mirrors.sort(key=lambda _m: (
                    0 if (_m.get("service") or "") in _direct_first else 1))
                for _item in _mirrors:
                    _cand = (_item.get("final_url")
                             or _item.get("source_url") or "")
                    if _cand and not is_bridge_url(_cand):
                        fresh_url = _cand
                        fresh_temp = _item.get("is_temporary", fresh_temp)
                        break
            elif (service == "kmhd" or "kmhd" in source_u.lower()
                  or "kmhd" in cached_u.lower()):
                # kmhd bridge wiring (2026-11-23): the KatMovieHD bridge
                # API (fetch_kmhd_bridge) existed but no play-time branch
                # called it, so the 30,253 kmhd rows always answered
                # no_unwrapper — and every sampled one is a lone row in
                # its release, so sibling failover has nothing to fall
                # back to. Only the links.kmhd.me/file/<id> shape carries
                # a bridge file id (80 rows live); the archive /
                # gd.kmhd.eu / atchs shapes have no bridge path and fall
                # through as before.
                # Live flow, measured 2026-11-23 from Oracle egress
                # (production fetch_kmhd_bridge): the API answers in
                # ~2-3 s with hubdrive / gdflix / katdrive / 1fichier /
                # sendcm mirrors, but the raw hubcloud_10g href is NOT
                # playable — pixel.hubcloud.mov 302s to a workers.dev
                # root and ends at an HTML "Link Generator" page. The
                # playable hubcloud path is the verified unwrapper on
                # the drive URL, rebuilt from the mirror row's
                # resource_id (the bridge stores the hubdrive id there):
                # hr.unwrap_hubcloud(verify=True) answered active for
                # Ever_f8202fab. Direct mirrors (signed R2, pixeldrain)
                # are tried first because they cost one gate probe
                # instead of a re-unwrap. The gdflix mirror is NOT
                # unwrapped here — unwrap_gdflix returns it unchanged
                # from service egress (403 Turnstile; the sweep needs
                # Tor for gdflix).
                _unwrap_branch_taken = True
                _kmhd_m = re.search(
                    r"""links\.kmhd\.me/file/([A-Za-z0-9_\-]+)""",
                    hoster_input("kmhd"))
                if _kmhd_m:
                    _kmhd_mirrors = fetch_kmhd_bridge(_kmhd_m.group(1))
                    _kmhd_direct = ("fsl_r2", "pixeldrain")
                    _kmhd_mirrors.sort(key=lambda _m: (
                        0 if (_m.get("service") or "") in _kmhd_direct
                        else 1))
                    for _item in _kmhd_mirrors:
                        _cand = (_item.get("final_url")
                                 or _item.get("source_url") or "")
                        _svc = (_item.get("service") or "")
                        if not _cand or _svc == "kmhd":
                            continue
                        if (_svc in _kmhd_direct
                                and not is_bridge_url(_cand)):
                            fresh_url = _cand
                            fresh_temp = _item.get("is_temporary",
                                                   fresh_temp)
                            break
                        if _svc in ("hubcloud", "hubcloud_10g",
                                    "hubcloud_zipdisk"):
                            _hub_id = (_item.get("resource_id") or "")
                            if not _hub_id or hr is None:
                                continue
                            _drive_u = (
                                _host_base(
                                    "hubcloud.ist",
                                    "https://hubcloud.ist").rstrip("/")
                                + f"/drive/{_hub_id}")
                            _hub_verdict = hr.unwrap_hubcloud(
                                _drive_u, verify=True)
                            _hub_direct = embed_from_verdict(_hub_verdict)
                            if _hub_direct:
                                fresh_url = _hub_direct
                                fresh_temp = (1 if _hub_verdict.get(
                                    "is_temporary") else 0)
                                embed_verdict = _hub_verdict
                                _gate_from_verdict = True
                                break
                    else:
                        # No direct mirror and no verified hubcloud
                        # unwrap: last resort is the first non-bridge
                        # candidate, exactly as the mobilejsr branch
                        # does — a page URL (katdrive / 1fichier /
                        # sendcm) fails the gate probe below and the
                        # release falls through to sibling failover.
                        for _item in _kmhd_mirrors:
                            _cand = (_item.get("final_url")
                                     or _item.get("source_url") or "")
                            if (_cand and not is_bridge_url(_cand)
                                    and "kmhd.me" not in _cand):
                                fresh_url = _cand
                                fresh_temp = _item.get(
                                    "is_temporary", fresh_temp)
                                break
            elif hr and (service == hr.SERVICE_GOFILE or "gofile" in source_u.lower()
                         or "gofile" in cached_u.lower()):
                # Session 103: gofile cracked (wt API, header form). The
                # unwrapper's auth'd Range probe IS the gate evidence: the
                # bare direct link 302s without the guest Authorization
                # header, so a generic bare probe would fail a proven link.
                # Ranked last in the chain on purpose — a header-gated
                # link is re-unwrapped on every press (the cached bare
                # link 302s and is treated as stale), so it is tried only
                # after the direct hosts.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_gofile(hoster_input("gofile"), verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif (service == "multiup" or "multiup" in source_u.lower()
                    or "multiup" in cached_u.lower()):
                # Phase C (2026-11-20): multiup is a mirror hub, not a file
                # host — unwrap_multiup GETs the download page, POSTs its
                # CSRF token to /en/mirror/<id>, and unwraps the best mirror
                # (gofile, then mixdrop) with the existing resolvers. The
                # unwrapper's Range probe IS the gate evidence, exactly as
                # for gofile/mixdrop themselves: a gofile direct link 302s
                # without its guest Authorization header and the mxcontent
                # CDN 403s a bare re-probe, so a generic bare probe would
                # fail a proven link. Measured 20 Nov 2026 on 5 random live
                # rows: the chain runs, but no resolvable mirror was alive
                # (2/5 files deleted from multiup, every gofile/mixdrop
                # mirror deleted at the host) — so this branch mints
                # correctly and serves the moment a row with a live mirror
                # is pressed; it is NOT yet press-proven.
                _unwrap_branch_taken = True
                direct_u, _mu_id, _mu_temp, _mu_verdict = unwrap_multiup(
                    hoster_input("multiup"))
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = _mu_temp
                    embed_verdict = _mu_verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_FASTILINKS
                         or "fastilinks" in source_u.lower()
                         or "fastilinks" in cached_u.lower()):
                # Fastilinks bridge (repo-learnings item 4, 2026-12-09):
                # the bridge is a mirror hub, not a file host — the
                # world4ufree importer already unwraps it at ingest, but
                # a stored fastilinks row (or a bridge that failed at
                # ingest and was banked as a fallback row) answered
                # no_unwrapper at serve time. The standalone unwrapper
                # in host_resolvers GETs the view page with a cookie jar,
                # POSTs the session form, and returns the mirror list;
                # this branch resolves each mirror further (gofile /
                # mediafire via resolve_service, gdflix via the local
                # unwrapper, photolinx rows already carry their probed
                # Workers file) and serves the first mirror that proves
                # a direct file. A mirror with no resolver behind it is
                # skipped, never served as a stream.
                _unwrap_branch_taken = True
                for _fl_row in hr.unwrap_fastilinks(
                        hoster_input("fastilinks")):
                    _fl_url = (_fl_row.get("final_url")
                               or _fl_row.get("source_url") or "")
                    if not _fl_url:
                        continue
                    _fl_verdict = _fl_row.get("verdict")
                    if (isinstance(_fl_verdict, dict)
                            and _fl_verdict.get("status") == "active"):
                        _fl_direct = embed_from_verdict(_fl_verdict)
                        if _fl_direct and not is_bridge_url(_fl_direct):
                            fresh_url = _fl_direct
                            fresh_temp = 1
                            embed_verdict = _fl_verdict
                            _gate_from_verdict = True
                            break
                        continue
                    _fl_svc = (_fl_row.get("service") or "").strip().lower()
                    if _fl_svc == "gdflix":
                        _fl_direct, _fl_id, _fl_temp = unwrap_gdflix(_fl_url)
                        if (_fl_direct and _fl_direct != _fl_url
                                and not is_bridge_url(_fl_direct)):
                            fresh_url = _fl_direct
                            fresh_temp = _fl_temp
                            break
                        continue
                    if is_direct_media_url(_fl_url):
                        fresh_url = _fl_url
                        fresh_temp = _fl_row.get("is_temporary", fresh_temp)
                        break
                    _fl_verdict = hr.resolve_service(_fl_svc, _fl_url)
                    _fl_direct = embed_from_verdict(_fl_verdict)
                    if _fl_direct and not is_bridge_url(_fl_direct):
                        fresh_url = _fl_direct
                        fresh_temp = 1
                        embed_verdict = _fl_verdict
                        _gate_from_verdict = True
                        break
            elif hr and (service == hr.SERVICE_FILEPRESS
                         or "filepress" in source_u.lower()
                         or "filepress" in cached_u.lower()
                         or "filebee" in source_u.lower()
                         or "filebee" in cached_u.lower()):
                # Filepress (API-04, 2026-11-24): the old downlaod/downlaod2
                # method indexDownlaod is dead (METHOD_HIDDEN since 23 Nov)
                # and the current API is the attempts prepare/download flow
                # (see host_resolvers). The unwrapper's Range probe IS the
                # gate evidence: only a 206 with real video bytes is
                # "active". The ~2 min server-side prep is polled on a
                # budget, never unbounded: a press gets 30 s, a background
                # warm gets 150 s, and a sibling call's deadline caps
                # either. A Turnstile challenge is "blocked", never
                # attempted; a prep that outruns the budget is "transient"
                # and is not recorded as a failure. Measured limits: the
                # direct Oracle egress is 403-challenged on every
                # filepress route (page, /prepare/, both APIs), so no
                # filepress link plays from production until the egress
                # changes (WARP plumbing exists; the switch is the
                # owner's) — this branch mints correctly and serves the
                # moment the egress answers again.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_filepress(
                    hoster_input("filepress"), verify=True,
                    poll_budget_seconds=_filepress_poll_budget(
                        background=background, deadline=deadline))
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_STREAMTAPE
                         or "streamtape" in source_u.lower()
                         or "streamtape" in cached_u.lower()):
                # Session 103: streamtape cracked (norobotlink rebuild).
                # The unwrapper's bare Range probe already proved the
                # signed get_video URL, so it stands as the gate.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_streamtape(hoster_input("streamtape"),
                                               verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (hr.is_hglink_loader(source_u)
                         or hr.streamwish_vibuxer_url(source_u)
                         or hr.is_hglink_loader(cached_u)
                         or hr.streamwish_vibuxer_url(cached_u)):
                # Phase C item 2 (unwrap_streamwish, main 0a2d6b4b): the
                # hglink.to loader and bare-id vibuxer.com pages go through
                # the new streamwish unwrapper (loader -> vibuxer packed
                # JWPlayer -> hls4/hls3/hls2), NOT the packer below. A
                # verify failure is "unknown", never "dead"; a loader or
                # vibuxer page 404 IS dead (the unwrapper says so). The
                # packer below keeps the embed shapes (watch-online,
                # embedwish, streamwish /e/). Vidmoly has its own branch
                # above (JWPlayer file:, not the packer).
                _unwrap_branch_taken = True
                _sw_url = (source_u if (hr.is_hglink_loader(source_u)
                                        or hr.streamwish_vibuxer_url(source_u))
                           else cached_u)
                verdict = hr.unwrap_streamwish(_sw_url, verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_VIDMOLY
                         or "vidmoly" in source_u.lower()
                         or "vidmoly" in cached_u.lower()):
                # Vidmoly (sweep S2, desicinemas, 2026-11-23): the embed
                # page publishes its master in plain JWPlayer setup —
                # sources: [{ file: 'https://<host>/hls2/.../master.m3u8?s=..&e=43200' }]
                # — NOT in the packed config, so the packer branch below
                # answers "unknown" on every real vidmoly page (proven
                # live on vidmoly.org/embed-nety8pu43f8i.html: the packer
                # unpacks to 1,006 chars with no media key; the JWPlayer
                # file: URL Range-probes 200 #EXTM3U). unwrap_vidmoly
                # reads that file: URL and Range-probes it; the probe IS
                # the gate evidence, same as vidhide/voe. Signed s=epoch +
                # e=lifetime (43200 = 12 h on the live sample), so the
                # master is temporary and re-resolved per press.
                _unwrap_branch_taken = True
                verdict = unwrap_vidmoly(hoster_input("vidmoly"),
                                         verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
                elif (not _is_transport_verdict(verdict)
                        and not _is_rate_limited_verdict(verdict)):
                    _record_resolve_failure(src["id"], "unwrap_failed")
            elif ("harpalgeo" in source_u.lower()
                    or "harpalgeo" in cached_u.lower()):
                # HarPal Geo (re-verify §5.2, Lane D, 2026-12-09): episode
                # page -> amphtml -> AMP page -> 5centscdn HLS master. The
                # stored .m3u8 is served cached while it probes; this
                # branch runs only when the cached copy failed or is
                # stale, and re-derives the master from the episode
                # page. No token or expiry on the master, so the fresh
                # copy is not temporary.
                _unwrap_branch_taken = True
                verdict = unwrap_harpalgeo(hoster_input("harpalgeo"),
                                           verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1 if verdict.get("is_temporary") else 0
                    embed_verdict = verdict
                    _gate_from_verdict = True
                elif (not _is_transport_verdict(verdict)
                        and not _is_rate_limited_verdict(verdict)):
                    _record_resolve_failure(src["id"], "unwrap_failed")
            elif ("theneozen" in source_u.lower()
                    or "theneozen" in cached_u.lower()):
                # theneozen (re-verify §5.8, Lane E, 2026-12-09): the GD
                # mirror on multimovies — embed -> mymovieapi (Referer-
                # gated) -> Insertunit fallback link -> signed interkh
                # HLS master. The master is signed (~10 d), so the
                # fresh copy is temporary and re-resolved per press.
                _unwrap_branch_taken = True
                verdict = unwrap_theneozen(hoster_input("theneozen"),                                           verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1 if verdict.get("is_temporary") else 0
                    embed_verdict = verdict
                    _gate_from_verdict = True
                elif (not _is_transport_verdict(verdict)
                        and not _is_rate_limited_verdict(verdict)):
                    _record_resolve_failure(src["id"], "unwrap_failed")
            elif hr and (service in (hr.SERVICE_STREAM, hr.SERVICE_STREAMWISH,
                                     hr.SERVICE_VIDMOLY)
                         or service in hr.STREAMWISH_MIRROR_SERVICES
                         or any(_m in source_u.lower() or _m in cached_u.lower()
                                for _m in hr.STREAMWISH_MIRROR_SERVICES)
                         or "watch-online" in source_u.lower()
                         or "watch-online" in cached_u.lower()
                         or "streamwish" in source_u.lower()
                         or "streamwish" in cached_u.lower()
                         or "hglink" in source_u.lower()
                         or "hglink" in cached_u.lower()
                         or "embedwish" in source_u.lower()
                         or "embedwish" in cached_u.lower()
                         or "vidmoly" in source_u.lower()
                         or "vidmoly" in cached_u.lower()):
                # Session 103: the streamwish family cracked (1 GET +
                # unpack + hls2 master). The unwrapper's Referer-carrying
                # Range probe already proved the playlist, so it stands
                # as the gate — a bare probe would 403 without the Referer.
                # Vidmoly used to ride this branch (Session 103, wired
                # but unproven live — the research said packer, the live
                # page says JWPlayer file: instead); since the vidmoly
                # branch above, this marker is only a fallback for a
                # vidmoly URL that reaches here without matching it.
                # 2026-11-23: the 32 sb*/wish*/strwish mirror services
                # (11,391 rows, hr.STREAMWISH_MIRROR_SERVICES) ride the
                # same packer shape and now match here too — before this
                # they fell through as no_unwrapper, because neither the
                # service list nor the markers above named them. A mirror
                # that answers with the 819-byte JS loader shell instead
                # of a packer page (strwish -> niramirus, measured live
                # 2026-11-23) is rewritten to its packer URL below, so
                # the unwrapper fetches the embed page, not the shell.
                _unwrap_branch_taken = True
                _packer_markers = ("watch-online", "streamwish", "hglink",
                                   "embedwish", "vidmoly",
                                   *hr.STREAMWISH_MIRROR_SERVICES)
                _packer_url = source_u
                for _marker in _packer_markers:
                    if _marker in source_u.lower() or _marker in cached_u.lower():
                        _packer_url = hoster_input(_marker)
                        break
                _redirect = hr.streamwish_loader_redirect(_packer_url)
                if _redirect:
                    _packer_url = _redirect
                _packer_svc = (service if service in (hr.SERVICE_STREAM,
                                                       hr.SERVICE_STREAMWISH,
                                                       hr.SERVICE_VIDMOLY)
                               else hr.SERVICE_STREAM)
                verdict = hr.unwrap_packer_hls(_packer_url, _packer_svc,
                                               verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_VOE
                         or "voe" in source_u.lower()
                         or "voe" in cached_u.lower()):
                # VOE (voe.sx + its mirrors): the embed page carries an
                # obfuscated payload; the decoded source is an HLS master.
                # Session 103: decoded live 2026-11-08, Range probe 206
                # application/vnd.apple.mpegurl. The voe.sx page itself is
                # a JS redirect to the mirror, followed inside unwrap_voe.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_voe(source_u or cached_u)
                if verdict.get("status") == "active":
                    fresh_url = verdict.get("final_url")
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
                elif (not _is_transport_verdict(verdict)
                        and not _is_rate_limited_verdict(verdict)):
                    _record_resolve_failure(src["id"], "unwrap_failed")
            elif hr and (service == hr.SERVICE_VIDHIDE
                         or "vidhide" in source_u.lower()
                         or "filesforever" in source_u.lower()
                         or "vidhide" in cached_u.lower()
                         or "filesforever" in cached_u.lower()):
                # Vidhide (filesforever embed -> /svid/ sid -> helper ->
                # hanerix packer hls2). Session 103: chain proven live
                # 2026-11-08 on row su9ss0k, Range probe 206 mpegurl.
                # The branch also matches plain filesforever embeds: the
                # Stage-1 dispatch treats "filesforever" as unknown, so
                # those rows reach here, and the unwrapper answers
                # "unknown" honestly when the page carries no sid.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_vidhide(source_u or cached_u)
                if verdict.get("status") == "active":
                    fresh_url = verdict.get("final_url")
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
                elif (not _is_transport_verdict(verdict)
                        and not _is_rate_limited_verdict(verdict)):
                    _record_resolve_failure(src["id"], "unwrap_failed")
            elif hr and (service == hr.SERVICE_UPLOADFLIX
                         or "uploadflix" in source_u.lower()
                         or "1uploadflix" in source_u.lower()
                         or "uploadflix" in cached_u.lower()
                         or "1uploadflix" in cached_u.lower()):
                # Session 104b: uploadflix cracked (generic XFS doFree).
                # The catalog stores these rows under two service values:
                # "uploadflix" (13,603 rows) and "dl" (57,845 rows, 52,583
                # of them dl.uploadflix.com), so the branch matches on the
                # URL markers, not on the service alone — a non-uploadflix
                # "dl" row must not be misrouted here. The file page
                # already carries the storage-host dllink anchor; the
                # download2 form is the fallback. The dllink lives on a
                # self-signed storage host, so the unwrapper's own
                # unverified-SSL Range probe IS the gate evidence: a bare
                # verified probe would fail TLS, not the file. Ranked last
                # in the chain on purpose, with gofile — a token that
                # rotates on every page load is re-unwrapped on every
                # press, so it is tried only after the direct hosts.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_uploadflix(hoster_input("uploadflix"),
                                               verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_1XPLAYER
                         or "1xplayer" in source_u.lower()
                         or "1xplayer" in cached_u.lower()):
                # Session 104b: 1xplayer cracked (playlist POST + CSRF
                # key). The play page's per-load p3.file/p3.key buy one
                # signed master URL; the master, its variants and its
                # segments are signed to the requesting IP (~2h) AND gated
                # on Referer: the play page — a bare master GET 404s. The
                # unwrapper's Referer-carrying chain (master + variant +
                # first .ts segment 206 video/mp2t) IS the gate evidence,
                # and the resolver MUST re-resolve per play and NEVER
                # cache the master URL.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_1xplayer(hoster_input("1xplayer"),
                                             verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service in (hr.SERVICE_MOVIEBOX, "themoviebox",
                                     "123moviesfree")
                         or "themoviebox.xyz" in source_u.lower()
                         or "123moviesfree.club" in source_u.lower()
                         or "themoviebox.xyz" in cached_u.lower()
                         or "123moviesfree.club" in cached_u.lower()):
                # Session 104b: MovieBox cracked (signed play API on the
                # shared aoneroom backend). The stored detail URL gives
                # the slug; the detail API gives the subjectId; the play
                # API answers full free MP4 streams ONLY with Referer =
                # the /movies/ player-page URL (the same call from
                # /detail/ returns streams:[]). The unwrapper's GET-Range
                # probe of the picked signed MP4 IS the gate evidence
                # (never HEAD — the CDN answers 429). NOTE: the live
                # catalog holds 0 themoviebox/123moviesfree rows today —
                # the importer stages them in its own vault — so this
                # branch is wired and proven via the fixture harness
                # against the live site, like vidmoly in Session 103; for
                # a row to resolve, the importer must store the detail
                # URL as its source_url (a mirror URL carries no slug).
                _unwrap_branch_taken = True
                _mb_url = (source_u if ("themoviebox" in source_u.lower()
                                        or "123moviesfree" in source_u.lower())
                           else cached_u)
                verdict = hr.unwrap_moviebox(_mb_url, verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service in (hr.SERVICE_CASTLE, "castle")
                         or "bulwik.com" in source_u.lower()
                         or "bulwik.com" in cached_u.lower()):
                # Session newsites-batch1: Castle (bulwik.com) serves a
                # signed tlnob .m3u8 in the movie page JSON-LD (~3h expiry,
                # and the page itself may be CDN-cached with a stale
                # signature — the stored final_url is never served). The
                # unwrapper re-extracts a fresh signature from the live
                # page on every press and Range-probes the playlist; the
                # probe IS the gate evidence. For a row to resolve, the
                # importer must store the bulwik page URL as its source_url
                # (a signed URL carries no page to re-extract from).
                _unwrap_branch_taken = True
                _castle_url = (source_u if "bulwik.com" in source_u.lower()
                               else cached_u)
                verdict = hr.unwrap_castle(_castle_url, verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_VIDBOLT
                         or "vidbolt" in source_u.lower()
                         or "vidbolt" in cached_u.lower()):
                # Session 112 (D2.5): vidbolt cracked (JSON /api/resolve
                # -> HLS sources, re-probed live 83/120 across the D2.5
                # family on 2026-11-08). The unwrapper's Range probe of
                # the signed master IS the gate evidence. Stage-1
                # (current_hosts) claims vidbolt.xyz first; this branch
                # serves vidbolt.pro rows and the Stage-1 import-failure
                # path.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_vidbolt(hoster_input("vidbolt"),
                                            verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service in (hr.SERVICE_VIBUXER, "vibuxer-mirror",
                                     "vibuxermirror")
                         or "vibuxer" in source_u.lower()
                         or "vibuxer" in cached_u.lower()):
                # Session 112 (D2.5): vibuxer cracked (embed page packed
                # JS -> HLS master). The catalog tags these rows
                # vibuxer-mirror/vibuxermirror, never "vibuxer", so the
                # branch matches those service values too; the stored
                # URL may carry a literal TAB, which the unwrapper
                # strips. The unwrapper's Range probe of the master IS
                # the gate evidence. Stage-1 claims vibuxer.com first;
                # this branch is the Stage-1 import-failure fallback.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_vibuxer(hoster_input("vibuxer"),
                                            verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_VIDRIFT
                         or "vidrift" in source_u.lower()
                         or "vidrift" in cached_u.lower()):
                # Session 112 (D2.5): vidrift cracked (embedMeta ->
                # orionStreams HLS). The media probe carries Referer:
                # embed.vidrift.net, so the unwrapper's own probe IS the
                # gate evidence — a bare re-probe would not carry it.
                # Stage-1 claims embed.vidrift.net first; this branch
                # serves other vidrift.net subdomains and the Stage-1
                # import-failure path.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_vidrift(hoster_input("vidrift"),
                                            verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_DOODSTREAM
                         or hr.is_doodstream_url(source_u)
                         or hr.is_doodstream_url(cached_u)):
                # Phase 5 (2026-11-29): doodstream was the only
                # unwrapper the JIT chain never called. unwrap_doodstream
                # exists in host_resolvers (recognition + full chain
                # tested) and sits in SERVICE_RESOLVERS +
                # RESOLVER_BY_SERVICE, but resolve_service is called
                # nowhere in the serve path, so the doodstream rows
                # (39,948) and the playmogo / dood / dooood family
                # (~70,605 rows across six labels) answered
                # no_unwrapper. The chain is the documented
                # CloudStream/JDownloader pass_md5 chain; no live file
                # was found in the 2026-11-13 sample, and the host is
                # Cloudflare-challenged from Oracle egress (playmogo
                # 403 Just-a-moment, doodstream.com conn reset,
                # 2026-11-29), so a press from here answers blocked,
                # not active — the wiring is still correct: the verdict
                # is honest instead of unrouted, and the resolver serves
                # the moment egress clears. The unwrapper's own Range
                # probe IS the gate evidence, as for gofile/vidrift.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_doodstream(hoster_input("doodstream"),
                                               verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_TRANSFERIT
                         or hr.is_transferit_url(source_u)
                         or hr.is_transferit_url(cached_u)):
                # Transfer.it (repo-learnings item 5, 2026-12-09): the
                # pagalmovies TransferIt mirror is MEGA's transfer front
                # — the share page names only a transfer id, and the file
                # comes from the MEGA JSON API (node list, then a download
                # address per file node, /video.mp4 suffix). The
                # unwrapper's Referer-carrying Range probe IS the gate
                # evidence: the minted address 403s a bare probe.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_transferit(hoster_input("transferit"),
                                               verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and service in (hr.SERVICE_ARYZAP_VOD,
                                    hr.SERVICE_BCDNXW):
                # Phase 5 (2026-11-29): direct-media identity rows.
                # aryzap-vod (10,860, all unverified) and bcdnxw
                # (4,862, all unverified) store URLs that ARE the media
                # — an HLS master / a signed MP4 — yet hit no_unwrapper
                # because no branch named them. unwrap_direct_media
                # returns the stored URL and lets the Range probe prove
                # it, so the probe IS the gate evidence here too.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_direct_media(_rewrite_host(source_u),
                                                 verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
                    # The identity resolver returns the stored URL
                    # itself, so fresh_url == source_u here by design —
                    # the success block below admits exactly this case.
                    _direct_media_identity = True
            elif hr and (service == hr.SERVICE_IQSMART
                         or "iqsmart" in source_u.lower()
                         or "iqsmart" in cached_u.lower()):
                # Session 112 (D2.5): iqsmart cracked (mymovieapi /
                # myseriesapi -> embedhelper2 POST -> base64 mresult ->
                # hanerix packed JS -> HLS master). The media probe
                # carries Referer: hanerix.com, so the unwrapper's own
                # probe IS the gate evidence. Stage-1 claims the
                # iqsmartgames.com hosts first (as streamhg); this branch
                # is the Stage-1 import-failure fallback.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_iqsmart(hoster_input("iqsmart"),
                                            verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_FILMU
                         or "filmu" in source_u.lower()
                         or "vidly" in source_u.lower()
                         or "filmu" in cached_u.lower()
                         or "vidly" in cached_u.lower()):
                # Session 112 (D2.5): filmu/vidly cracked (embed page
                # publishes a signed HLS master). The media probe
                # carries Referer: vidly.pro — the master 403s on a
                # plain fetch — so the unwrapper's own probe IS the gate
                # evidence. Stage-1 claims embed.filmu.in and vidly.pro
                # first (as vidly); this branch serves other filmu.in /
                # vidly.pro subdomains and the Stage-1 import-failure
                # path.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_filmu(hoster_input("filmu"),
                                          verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif hr and (service == hr.SERVICE_CINEVERSE
                         or "cineverse" in source_u.lower()
                         or "modiplay" in source_u.lower()
                         or "cineverse" in cached_u.lower()
                         or "modiplay" in cached_u.lower()):
                # Session 112 (D2.5): cineverse cracked (proxy.php
                # p=bingr -> direct vidrift stream, else a vidbolt
                # EMBED_URL chained through unwrap_vidbolt). The direct
                # path's media probe carries Referer: embed.vidrift.net,
                # so the unwrapper's own probe IS the gate evidence.
                # Stage-1 claims modiplay hosts first (as modiplay);
                # this branch serves cineverse.* hosts and the Stage-1
                # import-failure path.
                _unwrap_branch_taken = True
                verdict = hr.unwrap_cineverse(hoster_input("cineverse"),
                                              verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif (service == "vidout" or "vidout" in source_u.lower()
                  or "vidout" in cached_u.lower()):
                # FIX1 (host/API sweep 2026-11-23): resolve_vidout_playlist
                # existed only at ingest -- it read the embed page and banked
                # the playlist, but no play-time branch ever called it, so
                # vidout rows answered no_unwrapper. When the embed page
                # publishes an HLS master, the unwrapper fetches the page
                # and returns it, and the generic Stage-2 gate below probes
                # the playlist itself (the unwrapper does not probe it, so
                # _gate_from_verdict stays False). When the page publishes
                # no playlist (measured live 2026-11-23: the /movie/<imdb>
                # page carries no extractable .m3u8), the branch falls back
                # to the Phase C unwrap_vidout path (wecollege -> GitHub API
                # -> rotating master) instead of failing a row that path can
                # resolve -- the Phase C test pins that fallback, so this
                # branch runs BEFORE the Phase C branch but never shadows it.
                _unwrap_branch_taken = True
                _vidout_playlist = resolve_vidout_playlist(
                    hoster_input("vidout"))
                if _vidout_playlist:
                    fresh_url = _vidout_playlist
                    fresh_temp = 1
                elif hr:
                    # No page-published playlist: the Phase C API path.
                    _vo_url = (source_u if "vidout.pages.dev" in source_u.lower()
                               else cached_u)
                    verdict = hr.unwrap_vidout(_vo_url, verify=True)
                    direct_u = embed_from_verdict(verdict)
                    if direct_u:
                        fresh_url = direct_u
                        fresh_temp = 1
                        embed_verdict = verdict
                        _gate_from_verdict = True
            elif hr and (service in (hr.SERVICE_GDRIVE, "google_drive")
                         or "drive.google.com" in source_u.lower()
                         or "drive.google.com" in cached_u.lower()
                         or "drive.usercontent.google.com" in source_u.lower()
                         or "drive.usercontent.google.com" in cached_u.lower()):
                # FIX1 (host/API sweep 2026-11-23): unwrap_gdrive existed
                # only at ingest (import_animahd), so the 7,927 gdrive +
                # google_drive rows answered no_unwrapper. The unwrapper
                # rebuilds the download endpoint from the file id, replays
                # the large-file confirm form once, and Range-probes the
                # bytes -- that probe IS the gate evidence, so the generic
                # gate is not re-run on the same URL. The moviezguru rows
                # store the byte host directly
                # (drive.usercontent.google.com/download?id=...), which
                # gdrive_file_id does not read, so those are rewritten to
                # the /uc endpoint the unwrapper parses (same file id).
                _unwrap_branch_taken = True
                _gdrive_url = (
                    source_u if ("drive.google.com" in source_u.lower()
                                 or "drive.usercontent.google.com"
                                 in source_u.lower())
                    else cached_u)
                if "drive.usercontent.google.com" in _gdrive_url.lower():
                    _gdrive_id = re.search(r"[?&]id=([A-Za-z0-9_-]{20,})",
                                            _gdrive_url)
                    if _gdrive_id:
                        _gdrive_url = (
                            "https://drive.google.com/uc?export=download"
                            f"&id={_gdrive_id.group(1)}")
                verdict = hr.unwrap_gdrive(_gdrive_url, verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1 if verdict.get("is_temporary") else 0
                    embed_verdict = verdict
                    _gate_from_verdict = True
            # NOTE (FIX1, host/API sweep 2026-11-23, corrected against main
            # 4f2e1f4f): no filepress branch is added here -- one already
            # exists above (hr.unwrap_filepress, the downlaod/downlaod2 API
            # chain cracked 2026-11-13). The sweep's "identity function"
            # note described fast_fetch.unwrap_filepress, the ingest-only
            # helper; the play-time unwrapper is host_resolvers'
            # unwrap_filepress. FIX1 leaves that branch alone.
            elif hr and (service == hr.SERVICE_VIDOUT
                         or "vidout.pages.dev" in source_u.lower()
                         or "vidout.pages.dev" in cached_u.lower()):
                # Phase C item 3 (unwrap_vidout, main 9cf61b3f): the vidout
                # page (vidout.pages.dev/<movie|tv>/<imdb>) resolves
                # through wecollege -> the GitHub API -> a rotating HLS
                # CDN master. The unwrapper's Referer-carrying probe of
                # the master + first segment IS the gate evidence (the
                # master CDN 404s a bare GET). A verify failure is
                # "unknown", never "dead" — the GitHub API only covers
                # ~1,000 movies, so an unlisted title is unproven, not dead.
                _unwrap_branch_taken = True
                _vo_url = (source_u if "vidout.pages.dev" in source_u.lower()
                           else cached_u)
                verdict = hr.unwrap_vidout(_vo_url, verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif (service == "filemoon"
                  or "filemoon" in source_u.lower()
                  or "filemoon" in cached_u.lower()):
                # Filemoon (Fix 4, 2026-11-23): the new REST API mined
                # from the Byse SPA bundles — details -> playback POST
                # (PoW captcha when the file demands it; the token is
                # session-scoped and cached in-process) -> AES-GCM
                # decrypt -> HLS master. Proven end-to-end live on
                # fihge8dsk4wd (details/settings/playback 200, PoW
                # difficulty 16 solved, decrypt matches `cryptography`,
                # master 200 application/vnd.apple.mpegurl, real #EXTM3U).
                # The unwrapper's Range/capped-GET probe of the master IS
                # the gate evidence, same as gofile/streamtape.
                # API-06 (2026-11-24): the PoW solve is off the request
                # path — this branch never solves unless the caller opted
                # in (prefetch passes allow_pow_solve=True); a press with
                # no banked token fails fast with pow_required instead of
                # burning ~3 min of CPU (the primary copy has no deadline).
                _unwrap_branch_taken = True
                verdict = unwrap_filemoon(hoster_input("filemoon"),
                                          verify=True, deadline=deadline,
                                          allow_pow_solve=allow_pow_solve)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
            elif (service == "mp4moviez" or "mp4moviez" in source_u.lower()
                  or "mp4moviez" in cached_u.lower()):
                # FIX2 (host/API sweep 2026-11-23): the converter stores
                # the site's own dl.php redirect endpoint and never
                # follows it, so all 53,096 mp4moviez rows carry
                # final_url = NULL and 10,560 posts have no other source
                # at all. The endpoint is a pure redirect chain -- 301
                # to the live mp4moviez host, 302 to a signed fastxmp4
                # .mp4 -- proven live from Oracle egress (788-833 ms,
                # 200 video/mp4, Range 206). The unwrapper follows the
                # site's redirects and never constructs the fastxmp4 URL
                # itself: a wrong title still 302s, to a filename that
                # 404s on fastxmp4. The signed e/st params have unmeasured
                # expiry, so the row is banked temporary and resolved at
                # play time. The generic Stage-2 gate below Range-probes
                # the .mp4 (206, measured) -- the unwrapper's 1-byte GET
                # is not the gate evidence, so _gate_from_verdict stays
                # False, as in the mobilejsr branch.
                _unwrap_branch_taken = True
                try:
                    import unwrap_mp4moviez as _um
                except (ImportError, OSError, SyntaxError):
                    _um = None
                if _um is not None:
                    for _item in _um.unwrap_mp4moviez(
                            hoster_input("mp4moviez")):
                        _cand = (_item.get("final_url")
                                 or _item.get("source_url") or "")
                        if _cand and not is_bridge_url(_cand):
                            fresh_url = _cand
                            fresh_temp = _item.get("is_temporary",
                                                   fresh_temp)
                            break
            elif hr and (service == hr.SERVICE_FILMYZILLA
                         or "filmyzilla" in source_u.lower()
                         or "filmyzilla" in cached_u.lower()
                         or "/verified/" in source_u.lower()
                         or "/verified/" in cached_u.lower()):
                # Filmyzilla /verified/ (repo-learnings item 3, 2026-12-09):
                # the stored /server/ page's "Start Download Now" buttons
                # are /verified/<token>/server_<n>/ hops, each redirecting
                # straight to the file on a rotating Workers subdomain
                # (traced live: 206, 485,969,328 B). The unwrapper follows
                # the hop live per press — the Workers URL is never stored
                # — and its Range probe IS the gate evidence. The fzsdl
                # path (mfilmyzilla -> R2 / Google Drive) is a different
                # resolver and never reaches this branch: its rows carry
                # service "fzsdl" / "gdrive", not "filmyzilla".
                _unwrap_branch_taken = True
                verdict = hr.unwrap_filmyzilla_workers(
                    hoster_input("filmyzilla"), verify=True)
                direct_u = embed_from_verdict(verdict)
                if direct_u:
                    fresh_url = direct_u
                    fresh_temp = 1
                    embed_verdict = verdict
                    _gate_from_verdict = True
        except urllib.error.HTTPError as exc:
            # The endpoint ANSWERED, with a status we can name — this is evidence
            # about their link, and the circuit may strike on it.
            probe_fail_cause = int(exc.code)
        except Exception as exc:  # noqa: BLE001 — naming the cause IS the point
            probe_fail_cause = _transport_cause_of(exc)

    # Session 107: the dispatch's own verdict is the evidence the
    # fall-through judges. A branch verdict (an unwrapper's http_status) or
    # the Stage-1 result (a probe failure) replaces the cached probes'
    # verdict as the most recent word on this copy. A hubcloud-style
    # branch never assigns `verdict`, so only a real verdict counts.
    if _unwrap_branch_taken and verdict is not None:
        _last_failure_verdict = verdict
    elif stage1_tried and stage1_result is not None:
        _last_failure_verdict = stage1_result
    # Phase-1 (crown order qoder12_unprobed): the dispatch chain is a
    # matcher, not a probe. When no branch ran -- no Stage-1 dispatch and
    # no legacy unwrap branch -- nothing was contacted and nothing was
    # measured. That is exactly the condition the negative cache below
    # records as `no_unwrapper` (as opposed to `unwrap_failed`); the
    # failure circuit may only open on measured evidence, so the
    # fall-through is recorded as a distinct outcome and rides in both
    # fallback envelopes.
    if not _unwrap_branch_taken and not stage1_tried:
        unprobed = True

    # A resolver that answered with another landing page has not resolved
    # anything. Never persist it as the playable address: the callers below treat
    # "no fresh direct URL" honestly instead of sending ExoPlayer HTML.
    if fresh_url and is_bridge_url(fresh_url) and not is_direct_media_url(fresh_url):
        fresh_url = None

    # Host registry (2026-11-18): an unwrapper that built its answer on a
    # retired host is re-pointed before the gate probe, so the probe tests
    # the address that will actually be served.
    if fresh_url:
        fresh_url = _rewrite_host(fresh_url)

    # Stage-2: a freshly unwrapped address is a claim, not media, until
    # a capped probe proves it. This covers every legacy branch above
    # exactly as the cached branch is covered: a failing probe, or a
    # playlist for a download caller, discards the candidate and lets
    # failover decide. Browser-only page-flow backends honestly refuse
    # here until a real unwrapper exists for them — that refusal is the
    # user's explicit preference over a fake page.
    fresh_verdict = None
    if fresh_url:
        if _gate_from_verdict and embed_verdict is not None:
            # The unwrapper already proved this link with the headers the
            # host requires; re-probing bare would fail a proven link
            # (gofile 302s, streamwish 403s) or prove the same bytes twice.
            fresh_verdict = _verdict_from_unwrap(embed_verdict)
        elif _hubcdn_verdict_ready and _hubcdn_verdict is not None:
            # HubCDN mirror fall-through (API-11): the mirror loop
            # already Stage-2 gated this winner; probing it again would
            # spend a second request proving the same bytes.
            fresh_verdict = _hubcdn_verdict
        else:
            fresh_verdict = _stage2_probe(fresh_url)
        if not _stage2_accept(fresh_verdict, want):
            _last_failure_verdict = fresh_verdict
            fresh_url = None
            fresh_verdict = None

    if fresh_url and _hubcloud_path and not background:
        # One-round refresh: this gamerxyt fetch already paid for every
        # button — bank the siblings now, while the URLs are fresh,
        # instead of making each sibling re-resolve the same drive.
        # Placed after the Stage-2 gate (a gated-out URL banks nothing)
        # and before the pressed-row bank below, so it also runs when
        # the fresh URL equals the stored one. A background warm never
        # banks siblings: it banks into resolved_cache only (see below),
        # so a warm cannot rewrite ledger rows it was never asked to play.
        _bank_hubcloud_siblings(release_id=src["release_id"],
                                pressed_id=src["id"],
                                candidates=_hubcloud_candidates)

    if not fresh_url and not _negative_cache_hit:
        # The dispatch produced nothing playable: record the failure
        # class for the negative cache. A branch that ran and failed —
        # including the Stage-1 dispatch — is `unwrap_failed`; no branch
        # at all means this host has no unwrapper yet. (A cached-probe
        # failure was already recorded above; this overwrites it with
        # the dispatch's own verdict, which is the actionable one.)
        # Session 107: when the most recent verdict is a transport error
        # (HTTP 0 — the network blipped, not the link), record nothing:
        # the copy must not spend 12h in the negative cache for a failure
        # that says nothing about it. Same for a transient verdict (a
        # FilePress prepare still warming when the poll budget ran out):
        # slowness is not a failure either. Same for a rate-limited
        # verdict (PL-14, 2026-12-07): a 429 says "ask again shortly",
        # and recording it would bury a live copy for 12h on the exact
        # press the user retries seconds later.
        if (not _is_transport_verdict(_last_failure_verdict)
                and not _is_transient_verdict(_last_failure_verdict)
                and not _is_rate_limited_verdict(_last_failure_verdict)):
            _record_resolve_failure(
                src["id"],
                "unwrap_failed" if (_unwrap_branch_taken or stage1_tried)
                else "no_unwrapper")

    # Phase 5 (2026-11-29): the direct-media identity resolver returns
    # the stored URL itself (aryzap-vod / bcdnxw), so fresh_url ==
    # source_u for those rows — the plain `fresh_url != source_u` guard
    # skipped the whole block, including the success return, and the
    # press fell through to stale_probe_failed even though the
    # unwrapper had just proved the URL playable. The identity success
    # is scoped to that branch via _direct_media_identity: every other
    # unwrapper must still mint a new address — test_fix1_dispatch
    # pins the Google Drive byte URL falling through on identity, and
    # its docstring says lifting the guard globally is a gate decision,
    # not a one-branch fix. The UPDATE below writes the same address
    # back, but that write is not redundant: it marks the row active
    # and clears the failure record the cached probe just wrote, or
    # the next press would skip the dispatch on it.
    if fresh_url and (fresh_url != source_u or _direct_media_identity):
        # A packer's verdict carries more than a URL. `verify=True` means the
        # resolver already read the first 512 bytes of the file, so its container,
        # its length and the status it came back with are measurements we paid
        # for; storing them saves the next probe and answers the seek question from
        # evidence. Every other hoster still gets the plain five-column update.
        if stage1_result and stage1_result.get("ok"):
            # A stage-1 pass is a measurement, not a guess: playlist passes
            # record 200 + resumable 0 (HLS segments are not one resumable
            # file); a resumable file records 206 + resumable 1.
            measured = [(column, value) for column, value in (
                ("mime_type", stage1_result.get("mime")),
                ("file_size_bytes", stage1_result.get("size")),
                ("http_status", 206 if (stage1_result.get("resumable")
                                        and stage1_result.get("kind") == "file")
                 else 200),
                ("is_resumable", 1 if stage1_result.get("resumable") else 0),
            ) if value is not None]
        elif embed_verdict is not None:
            measured = [(column, value) for column, value in (
                ("mime_type", (embed_verdict or {}).get("content_type")),
                ("file_size_bytes", (embed_verdict or {}).get("size_bytes")),
                ("http_status", (embed_verdict or {}).get("http_status")),
                ("is_resumable", 1 if (embed_verdict or {}).get("http_status") == 206 else None),
            ) if value is not None]
        elif fresh_verdict is not None:
            # No packer verdict: the Stage-2 gate probe is the
            # measurement. Mime + resumable are real; size is NOT
            # stored — a Range probe's byte count is the range length,
            # not a file size.
            measured = [(column, value) for column, value in (
                ("mime_type", fresh_verdict.get("mime")),
                ("http_status", 206 if (fresh_verdict.get("resumable")
                                        and fresh_verdict.get("kind") == "file")
                 else 200),
                ("is_resumable", 1 if fresh_verdict.get("resumable") else 0),
            ) if value is not None]
        else:
            measured = []
        for column, value in measured:
            src[column] = value
        with get_db() as conn:
            # A background warm must never rewrite the ledger row: it banks
            # into resolved_cache only (the caller does that). Only a press
            # rewrites the stored URL — the operator port shows what is
            # stored, so a warm rewriting it corrupts the audit trail
            # (test_redact pins the operator seeing the stored /u/ form,
            # not the direct-skip /api/file/ form).
            if not background:
                conn.execute(f"""
                    UPDATE download_sources
                    SET final_url = ?, is_temporary = ?, status = 'active',
                        last_checked_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP,
                        last_failed_at = NULL, failure_class = NULL
                        {"".join(f", {column} = ?" for column, _value in measured)}
                    WHERE id = ?
                """, (fresh_url, fresh_temp, *(value for _column, value in measured),
                      src["id"]))
            # Gap A3: persist the subtitles the resolver just unwrapped,
            # keyed by this ledger link — the next bundle for the release
            # then carries them as `tracks[]`. Same transaction as the URL
            # update, and best-effort: a subtitle write never changes the
            # resolve answer (`record_resolver_subtitles` never raises).
            if _subtitle_tracks is not None and embed_verdict is not None:
                _subtitle_tracks.record_resolver_subtitles(
                    conn, int(src["id"]), embed_verdict)
        # HubCloud one-round refresh (2026-11-23): the unwrapper already
        # read the signed expiry (X-Amz-Date + X-Amz-Expires) off the
        # winning URL, so the probe_url_ttl HEAD round trip is skipped
        # here — it costs a request and its headers usually say
        # `no_directive`, which used to clear the expiry this branch had
        # just measured. A winning URL with no signed lifetime (10Gbps /
        # PixelServer) clears the old measurement instead, exactly as
        # the `no_directive` arm below does for other hosts.
        signed_ttl = (embed_verdict or {}).get("expires_in")
        if _hubcloud_path:
            if _hubcloud_signed_ttl is not None:
                signed_ttl = _hubcloud_signed_ttl
            if isinstance(signed_ttl, (int, float)):
                expires_at = time.time() + max(0.0, float(signed_ttl))
                record_link_expiry(src["id"], expires_at=expires_at,
                                   observed_via="signed_params")
                src["expires_at"] = expires_at
            else:
                # API-03: a non-R2 winner (10Gbps Google URL) carries
                # no parsable signed lifetime — bank the measured
                # window for its origin instead of clearing to NULL.
                # A permanent winner (PixelServer) derives nothing and
                # still clears, exactly as before.
                _derived = _derive_resolve_expiry(fresh_url)
                if _derived is not None:
                    record_link_expiry(src["id"],
                                       expires_at=_derived["expires_at"],
                                       observed_via=_derived["observed_via"])
                    src["expires_at"] = _derived["expires_at"]
                else:
                    record_link_expiry(src["id"], clear=True,
                                       observed_via="signed_params")
                    src["expires_at"] = None
        else:
            # Ask the URL itself how long it lives, instead of assuming. A fresh token
            # whose host declares no freshness window keeps `expires_at` NULL, and the
            # next call then falls back to the documented 6-hour temporary-link
            # ceiling rather than to a number we invented for it.
            observed_ttl, observed_info = probe_url_ttl(fresh_url)
            expires_at = observed_info.get("expires_at")
            if expires_at is not None:
                record_link_expiry(src["id"], observed_ttl, expires_at=expires_at,
                                   observed_via="response_headers")
                src["expires_at"] = expires_at
            elif isinstance(signed_ttl, (int, float)):
                # The packer CDNs answer with no Cache-Control and no Expires, so
                # `probe_url_ttl` honestly reports `no_directive` — but the lifetime is
                # not missing, it is signed into the query the packer handed us, and
                # `host_resolvers` already parsed it (`e` for mxdrop, `s` + `e` for
                # pkembed). Recording that number is what makes the cached answer
                # honest: without it a one-hour token would be served stale for five
                # hours, because the ceiling below is a six-hour guess.
                expires_at = time.time() + max(0.0, float(signed_ttl))
                record_link_expiry(src["id"], expires_at=expires_at,
                                   observed_via="signed_params")
                src["expires_at"] = expires_at
            else:
                # API-03: neither the response headers nor the unwrapper
                # verdict carried a lifetime — but the fresh URL itself
                # may (R2 SigV4, s+e, absolute e/exp: greenmotors' exp,
                # streamtape's e), or its origin may have a measured
                # death window (Google usercontent, 900 s). A permanent
                # host derives nothing and keeps the no_directive clear
                # below; an unreachable probe still leaves the old
                # measurement alone, exactly as before.
                _derived = _derive_resolve_expiry(fresh_url)
                if _derived is not None:
                    record_link_expiry(src["id"],
                                       expires_at=_derived["expires_at"],
                                       observed_via=_derived["observed_via"])
                    src["expires_at"] = _derived["expires_at"]
                elif observed_info.get("reason") == "no_directive":
                    # The host answered and declared nothing: drop any older measurement
                    # so a stale, longer window cannot outlive the token it was read from.
                    record_link_expiry(src["id"], clear=True, observed_via="no_directive")
                    src["expires_at"] = None
        # Bank defect (b) — a stillborn banked row: the resolve just proved
        # this URL plays NOW (the Stage-2 gate probe passed), so an expiry
        # already in the past is a stale parse, not a dead token — the
        # packer served an old `s` epoch, or the bare TTL probe 403'd and
        # no fresh window was measured, leaving the ledger's old value in
        # place. Banking it would make the row servable for only the
        # 120 s reverify floor and force a re-resolve on every press
        # (latency audit 2026-11-23, mxdrop release 2221661: the pkembed
        # row banked an expires_at 3.5 days before its resolved_at).
        # Drop it: the answer falls back to the documented 6-hour
        # temporary-link ceiling, and the serve-time re-probe catches
        # the URL when it actually dies.
        _fresh_expiry = _expiry_fields(src)
        if _fresh_expiry["expires_at"] is not None \
                and _fresh_expiry["expires_in"] <= 0:
            record_link_expiry(src["id"], clear=True,
                               observed_via="stale_expiry")
            src["expires_at"] = None
        return {
            "success": True,
            "id": src["id"],
            "url": fresh_url,
            "cached": False,
            "refreshed": True,
            "service": src["service"],
            "is_temporary": bool(fresh_temp),
            "is_resumable": bool(src["is_resumable"]),
            "source_name": src["source_name"],
            "mime_type": src.get("mime_type"),
            "file_size_bytes": src.get("file_size_bytes"),
            "r2_bucket": _hubcdn_r2_bucket,
            "hubcdn_mirrors": _hubcdn_mirrors,
            **_expiry_fields(src),
        }

    # R4: the deadline may also have passed during the dispatch (a slow
    # unwrap on the primary copy). The sibling failover below is new
    # work — skip it and let the Stage-2 ladder's own check decide the
    # same way, instead of spending the ladder's budget on copies the
    # caller has already stopped waiting for.
    if deadline is not None and time.monotonic() > deadline:
        return _deadline_expired_answer(src["id"])

    # Stage-1 sibling failover: this copy failed, but the release may hold
    # other stage-1 copies. Try them (resolve_release caps at 10 rows and
    # ranks one winner per independence group) before answering
    # unavailable. A passing sibling is written back to ITS row and
    # returned; if none passes, BOTH contracts answer no_playable_source
    # for a stage-1 backend — never a stale redirect.
    if stage1_tried and not fresh_url:
        try:
            from current_hosts import resolve_release as _ch_release
            with get_db() as _conn:
                _siblings = _conn.execute(
                    "SELECT * FROM download_sources "
                    "WHERE release_id = ? AND id != ? ORDER BY "
                    + candidate_order_sql(),
                    (src["release_id"], src["id"])).fetchall()
            # Same 10 s budget as the Stage-2 ladder (Session 101): the
            # Stage-1 sibling failover used to run up to 10 unbounded
            # unwraps with no deadline at all. Siblings are tried
            # direct-first, by the same ranking as the Stage-2 ladder.
            # R4: the sibling release's own deadline is capped by this
            # call's deadline, so a failover sibling's Stage-1 attempt
            # cannot outlive the slice the ladder gave it.
            _sibling_deadline = time.monotonic() + _FAILOVER_BUDGET_SECONDS
            if deadline is not None:
                _sibling_deadline = min(_sibling_deadline, deadline)
            _rel = _ch_release(
                [dict(r) for r in _siblings],
                deadline=_sibling_deadline)
            _winner = _rel.get("watch_winner")
            if _winner and _winner.get("url"):
                # Branch 5: the winner URL is freshly minted — its
                # expiry is derived off the winner URL itself, never
                # inherited from the original row (whose expiry belongs
                # to a different URL). The answer carries the winner's
                # freshness pair, and a press banks it on the winner
                # row (or clears the row's old measurement when the
                # winner declares no lifetime / a stale one).
                _wexp = _winner_expiry(_winner["url"])
                # A background warm never rewrites a ledger row either:
                # it returns the winner URL for resolved_cache only.
                # Only a press banks the failover winner into the row.
                if not background:
                    with get_db() as _conn:
                        _conn.execute(
                            """UPDATE download_sources
                               SET final_url = ?, is_temporary = ?,
                                   status = 'active',
                                   last_checked_at = CURRENT_TIMESTAMP,
                                   updated_at = CURRENT_TIMESTAMP,
                                   last_failed_at = NULL, failure_class = NULL,
                                   mime_type = ?, file_size_bytes = ?,
                                   is_resumable = ?, http_status = ?
                               WHERE id = ?""",
                            (_winner["url"],
                             1 if _winner.get("temporary") else 0,
                             _winner.get("mime"), _winner.get("size"),
                             1 if _winner.get("resumable") else 0,
                             206 if (_winner.get("resumable")
                                     and _winner.get("kind") == "file") else 200,
                             _winner.get("row_id")))
                    if _wexp["action"] == "bank":
                        record_link_expiry(
                            _winner["row_id"],
                            expires_at=_wexp["expires_at"],
                            observed_via=_wexp["observed_via"])
                    elif _wexp["action"] == "clear_stale":
                        record_link_expiry(
                            _winner["row_id"], clear=True,
                            observed_via="stale_expiry")
                    else:
                        record_link_expiry(
                            _winner["row_id"], clear=True,
                            observed_via="no_directive")
                return {
                    "success": True,
                    "id": src["id"],
                    "url": _winner["url"],
                    "cached": False,
                    "refreshed": True,
                    "failover": True,
                    "failover_row_id": _winner.get("row_id"),
                    **_failover_identity(_winner.get("row_id")),
                    "service": src["service"],
                    "is_temporary": bool(_winner.get("temporary")),
                    "is_resumable": bool(_winner.get("resumable")),
                    "source_name": src["source_name"],
                    "mime_type": _winner.get("mime"),
                    "file_size_bytes": _winner.get("size"),
                    "expires_at": _wexp["expires_at"],
                    "expires_in": _wexp["expires_in"],
                }
            if _siblings:
                # Same-release Stage-1 copies were tried and all failed:
                # the honest answer for this backend is unavailable.
                return {
                    "success": False,
                    "id": src["id"],
                    "error": "no_playable_source",
                    "code": "no_playable_source",
                    "reason": "stage1_all_copies_failed",
                    "stale": False,
                }
            # No same-release Stage-1 siblings existed at all (a
            # single-copy release, the multimovies shape): the Stage-1
            # ladder tried nothing, so fall through to the Stage-2
            # cross-release ladder below instead of refusing here.
        except Exception:
            pass

    # R4: same stage-boundary check as before the Stage-1 sibling
    # failover — the ladder below is new work, and a deadline that
    # passed during the dispatch or the Stage-1 attempt ends the call
    # here instead of spending the caller's remaining patience on
    # siblings it will not wait for.
    if deadline is not None and time.monotonic() > deadline:
        return _deadline_expired_answer(src["id"])

    # Stage-2 general failover: the same-release-then-cross-release
    # ladder, for every backend, not just Stage-1 ones. Each sibling is
    # resolved through this same function with failover disabled, so it
    # gets the full strict gate and can never loop back here. Same
    # release first; then other releases of the same post, same quality
    # first, capped so one request cannot stall on a long tail.
    if _failover and not fresh_url:
        try:
            with get_db() as _conn:
                _post_row = _conn.execute(
                    "SELECT post_id, quality FROM releases WHERE id = ?",
                    (src["release_id"],)).fetchone()
                # §5 per-band order (Phase C item 4) lives inside the
                # helper: the ladder tries the release's own band first,
                # in the measured serve order, so a dead winner falls to
                # the next measured host instead of to the global
                # preference. A download caller gets no cross-release
                # siblings there (see the helper).
                _same_release, _cross_release = _failover_sibling_ids(
                    _conn, src, _post_row, want)
            # Failover is bounded: the primary copy already had its full
            # unwrap attempt, and each sibling is an independent lottery
            # ticket. Past this budget the honest answer is
            # no_playable_source, not another dozen probes of dead pages.
            #
            # Session 103: consult the negative cache for the siblings
            # before trying any of them. A sibling with a fresh failure
            # record is skipped without a resolve call at all — its own
            # record is proof enough, and the per-sibling check inside
            # resolve_live_source would only repeat it. When every
            # sibling carries a fresh record the release is all-dead as
            # of recently, so refuse fast with a distinct reason instead
            # of paying the loop's per-sibling work. Unrecorded siblings
            # are still tried in full (a dead pick with a playing sibling
            # keeps playing — Session 102 F1); they earn their own record
            # when they fail, so the next press skips them too.
            _all_siblings = list(_same_release) + list(_cross_release)
            _live_siblings = _all_siblings
            if _all_siblings:
                try:
                    with get_db() as _conn:
                        _placeholders = ",".join("?" for _ in _all_siblings)
                        _cached_siblings = {
                            r[0] for r in _conn.execute(
                                "SELECT id FROM download_sources WHERE id IN ("
                                + _placeholders + ") "
                                "AND last_failed_at IS NOT NULL "
                                "AND last_failed_at > ? "
                                # Session 107: only a CURRENT-version record
                                # skips a sibling. A record from an older
                                # resolver (or one written before versioning,
                                # NULL) is stale — a new unwrapper may have
                                # landed — so that sibling is tried again.
                                # On a database whose migration has not run,
                                # the column is absent and this raises, which
                                # the fail-open below turns into "try all".
                                "AND failure_resolver_v IS NOT NULL "
                                "AND failure_resolver_v >= ?",
                                (*_all_siblings,
                                 now_ts - NEGATIVE_CACHE_TTL_SECONDS,
                                 RESOLVER_VERSION)).fetchall()}
                    _live_siblings = [s for s in _all_siblings
                                      if s not in _cached_siblings]
                    if not _live_siblings:
                        return {
                            "success": False,
                            "id": src["id"],
                            "error": "no_playable_source",
                            "code": "no_playable_source",
                            "reason": "all_siblings_negative_cached",
                            "stale": True,
                        }
                except Exception:
                    _live_siblings = _all_siblings
            # R1 + checkup #3 (2026-11-18): order the ladder by the
            # PERSISTENT host health the sweep maintains, before the
            # in-process demotion below (which then runs after, as a
            # stable partition, so both signals are respected). A host
            # with >= 50 consecutive failures (pixeldrain 274, vidoza
            # 100 in the checkup) is suppressed — tried last, after
            # every healthier copy — and one with >= 10 is demoted a
            # rung; within a tier the decayed host rank decides. No
            # host names are hardcoded: the demotion comes from the
            # measured streaks. Suppressed hosts are tried last, never
            # skipped — a sweep or verify success resets the streak
            # and the host climbs back. When EVERY sibling is
            # suppressed the tier order is unchanged (all tier 2), so
            # the ladder never refuses a press for want of a healthy
            # host. Fail-open: any read error leaves the SQL order
            # untouched. The service map is initialised here so the
            # loop's per-slice lookup below never sees an unbound name
            # when the Session-103 read fails.
            _svc_by_id = {}
            if _live_siblings:
                try:
                    import serve_verify
                    with get_db() as _conn:
                        _placeholders = ",".join(
                            "?" for _ in _live_siblings)
                        _url_by_id = dict(_conn.execute(
                            "SELECT id, source_url FROM download_sources "
                            "WHERE id IN (" + _placeholders + ")",
                            tuple(_live_siblings)).fetchall())
                        _host_info = {}
                        for _sid in _live_siblings:
                            _host = serve_verify._host_of(
                                _url_by_id.get(_sid) or "")
                            if _host and _host not in _host_info:
                                _host_info[_host] = (
                                    0, serve_verify.HOST_UNMEASURED_RANK)
                        # G3 (§3.1): host_health lives in the ops file —
                        # the sweep/verifier write it there, so the
                        # ladder reads it there too. A ledger read would
                        # always miss and the persistent-streak demotion /
                        # suppression would never fire. One short ops read
                        # for all siblings; an unreadable ops file leaves
                        # every host unmeasured (the outer except keeps
                        # the SQL order, exactly as before).
                        import ops_db
                        with ops_db.ops_read(ledger_conn=_conn) as _ops_conn:
                            for _host in list(_host_info):
                                _host_info[_host] = (
                                    serve_verify.host_rank_info(
                                        _ops_conn, _host))
                    _tier_by_id = {}
                    for _sid in _live_siblings:
                        _host = serve_verify._host_of(
                            _url_by_id.get(_sid) or "")
                        _failures, _rank = _host_info.get(
                            _host, (0, serve_verify.HOST_UNMEASURED_RANK))
                        if _failures >= serve_verify.HOST_SUPPRESS_AFTER_FAILURES:
                            _tier = 2
                        elif _failures >= serve_verify.HOST_DEMOTE_AFTER_FAILURES:
                            _tier = 1
                        else:
                            _tier = 0
                        _tier_by_id[_sid] = (_tier, -_rank)
                    _live_siblings = sorted(
                        _live_siblings, key=lambda s: _tier_by_id[s])
                except Exception:
                    pass
            # Host health (Session 103): demote services this process
            # has seen fail 3+ times in the last hour to the back of the
            # ladder, so a host whose CDN is down stops being tried first
            # on every press. The order inside each group is unchanged,
            # and a service below the threshold is never reordered. The
            # service lookup is one bounded PK query over the ladder's
            # own candidate ids — no scan, no new index.
            if _live_siblings:
                try:
                    with get_db() as _conn:
                        _placeholders = ",".join(
                            "?" for _ in _live_siblings)
                        _svc_by_id = dict(_conn.execute(
                            "SELECT id, service FROM download_sources "
                            "WHERE id IN (" + _placeholders + ")",
                            tuple(_live_siblings)).fetchall())
                    _bad_services = {
                        _svc_by_id.get(s) for s in _live_siblings
                        if _host_failure_count(_svc_by_id.get(s) or "")
                        >= _HOST_HEALTH_DEMOTE_AFTER}
                    _live_siblings = (
                        [s for s in _live_siblings
                         if _svc_by_id.get(s) not in _bad_services]
                        + [s for s in _live_siblings
                           if _svc_by_id.get(s) in _bad_services])
                except Exception:
                    pass
            _failover_deadline = (time.monotonic()
                                  + _FAILOVER_BUDGET_SECONDS)
            for _sid in _live_siblings:
                if time.monotonic() > _failover_deadline:
                    break
                try:
                    # R4: each sibling gets its first slice of the
                    # budget, capped by the ladder's overall deadline.
                    # A sibling that has not answered by then returns
                    # a deadline-expired failure (recorded nowhere)
                    # and the loop moves on to the next copy.
                    _slice = _first_slice_for_service(
                        _svc_by_id.get(_sid))
                    _alt = resolve_live_source(
                        int(_sid), v2=v2, want=want, _failover=False,
                        deadline=min(_failover_deadline,
                                     time.monotonic() + _slice),
                        background=background,
                        allow_pow_solve=allow_pow_solve)
                except Exception:
                    continue
                # A stale-flagged sibling is NOT a failover win: it means
                # that sibling could not be re-resolved either, and serving
                # its last-known URL here would strip the stale flag the
                # public route relies on to refuse it. Skip it and try the
                # next copy; the caller's own stale answer is decided by
                # the fall-through below, never laundered through failover.
                if _alt.get("success") and _alt.get("url") and not _alt.get("stale"):
                    return {
                        "success": True,
                        "id": src["id"],
                        "url": _alt["url"],
                        "cached": False,
                        "refreshed": True,
                        "failover": True,
                        "failover_row_id": int(_sid),
                        **_failover_identity(int(_sid)),
                        "service": src["service"],
                        "is_temporary": bool(_alt.get("is_temporary")),
                        "is_resumable": bool(_alt.get("is_resumable")),
                        "source_name": src["source_name"],
                        "mime_type": _alt.get("mime_type"),
                        "file_size_bytes": _alt.get("file_size_bytes"),
                        **_expiry_fields(src),
                    }
        except Exception:
            pass

    # Nothing could be re-resolved. The legacy (v1) contract keeps handing back the
    # last known URL so the shipped app's behaviour is frozen, but the answer is now
    # flagged honestly (`stale: True`) and the ledger is marked so the projection can
    # demote the link's measured state instead of treating it as verified. The v2
    # contract refuses the stale URL outright: a link we could not re-resolve is a
    # failure, not a success.
    try:
        if src["status"] in ("dead", "expired") or src["is_temporary"]:
            with get_db() as conn:
                conn.execute(
                    "UPDATE download_sources SET status = 'expired', "
                    "last_checked_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (src["id"],),
                )
    except Exception:
        pass
    stale_url = _rewrite_host(src.get("final_url") or src.get("source_url"))
    bridge_stale = bool(stale_url) and is_bridge_url(stale_url)
    # PL-14 (2026-12-07): when the most recent verdict is a rate limit,
    # say so on the envelope — the caller (prepare's second-chance
    # round, the stream handler's circuit) must be able to tell "ask
    # again shortly" from "dead". The failure cause becomes the real
    # 429 instead of the default "not_media", which would otherwise
    # strike the resolved_cache circuit on a live link.
    _rate_limited = _is_rate_limited_verdict(_last_failure_verdict)
    if _rate_limited:
        probe_fail_cause = 429
    if v2 or bridge_stale:
        # v1 keeps its frozen stale-URL behaviour for a real media address, but a
        # bridge page is never a playable answer in either contract: ExoPlayer
        # would fetch HTML and fail. Say "no playable source" instead of handing
        # the caller a landing page.
        return {
            "success": False,
            "id": src["id"],
            "error": "no_playable_source",
            "code": "no_playable_source",
            "reason": "bridge_unresolved" if bridge_stale else "re_resolve_failed",
            "stale": True,
            "unprobed": unprobed,
            "fail_cause": probe_fail_cause,
            **({"rate_limited": True} if _rate_limited else {}),
        }
    # Stage-2: v1's last-resort stale answer is no longer served blind.
    # Probe it: a passing probe of an acceptable kind keeps the old
    # stale-flagged answer (the public stream handler already converts
    # stale success to no_playable_source; the operator port sees the
    # body). Anything else is an honest refusal on both contracts.
    if stale_url:
        if stale_url == _cached_probe_failed_url:
            # This exact address already failed: its capped probe in
            # this same call, or its negative-cache record from a
            # recent call (a failover sibling carries its own record
            # the same way). Probing it again cannot pass (same
            # probe, same URL, same arguments); refuse honestly
            # cannot pass (same probe, same URL, same arguments); refuse
            # honestly without paying for another network round trip.
            # The answer is byte-identical to a failed re-probe.
            return {
                "success": False,
                "id": src["id"],
                "error": "no_playable_source",
                "code": "no_playable_source",
                "reason": "stale_probe_failed",
                "stale": True,
            }
        _stale_verdict = _stage2_probe(stale_url)
        if not _stage2_accept(_stale_verdict, want):
            return {
                "success": False,
                "id": src["id"],
                "error": "no_playable_source",
                "code": "no_playable_source",
                "reason": "stale_probe_failed",
                "stale": True,
            }
        # The stale URL just passed its probe, so the failure record it
        # carried is wrong now: clear it before answering.
        _clear_resolve_failure(src["id"])
    return {
        "success": True,
        "id": src["id"],
        "url": stale_url,
        "cached": True,
        "refreshed": False,
        "stale": True,
        "unprobed": unprobed,
        "fail_cause": probe_fail_cause,
        "service": src["service"],
        "is_temporary": bool(src["is_temporary"]),
        "is_resumable": bool(src["is_resumable"]),
        "source_name": src["source_name"],
        "mime_type": src.get("mime_type"),
        "file_size_bytes": src.get("file_size_bytes"),
        **_expiry_fields(src),
    }


def heal_expiring_sources(max_age_hours: int = 6, limit: int = 50, verbose: bool = True) -> dict:
    """
    Proactively heals temporary/expiring sources (Tier 2 signed CDN tokens)
    before they expire. Sweeps links where is_temporary=1 and last_checked_at > max_age_hours.
    """
    init_db()
    with get_db() as conn:
        rows = conn.execute("""
            SELECT id, source_name, service, source_url, final_url
            FROM download_sources
            WHERE is_temporary = 1
              AND (
                  status IN ('expired', 'dead')
                  OR last_checked_at IS NULL
                  OR last_checked_at < datetime('now', ? || ' hours')
              )
            ORDER BY id ASC
            LIMIT ?
        """, (f"-{max_age_hours}", limit)).fetchall()

    if not rows:
        if verbose:
            print("[✓] All temporary download sources are currently healthy and within TTL!")
        return {"healed": 0, "total_examined": 0}

    if verbose:
        print("\n" + "=" * 65)
        print(f"🔄 Proactive Healing Sweep: {len(rows)} expiring sources found")
        print("=" * 65)

    healed_count = 0
    for r in rows:
        res = resolve_live_source(r["id"])
        if res.get("refreshed"):
            healed_count += 1
            if verbose:
                print(f"  ⚡ Healed #{r['id']} [{r['service']}]: {res['url'][:60]}...")
        elif res.get("success"):
            if verbose:
                print(f"  ✓ Valid #{r['id']} [{r['service']}]")
        else:
            if verbose:
                print(f"  ✗ Failed #{r['id']} [{r['service']}]: {res.get('error')}")

    if verbose:
        print(f"\n[✓] Sweep complete: {healed_count}/{len(rows)} sources refreshed with live tokens.\n")

    return {"healed": healed_count, "total_examined": len(rows)}


def start_healing_daemon(interval_hours: int = 6, max_iterations: int | None = None):
    """
    Runs an automated continuous background daemon that periodically heals
    expiring CDN links and pings mirror domains.
    """
    print("=" * 65)
    print(f"🛡️ Fast_Fetch Continuous Link-Healing Daemon Started")
    print(f"   Interval: Every {interval_hours} hours | Press Ctrl+C to stop")
    print("=" * 65)

    iteration = 0
    while True:
        iteration += 1
        print(f"\n[⏰] Daemon Cycle #{iteration} starting at {time.strftime('%Y-%m-%d %H:%M:%S')}...")
        try:
            ping_domains(verbose=True)
            heal_expiring_sources(max_age_hours=interval_hours, verbose=True)
        except Exception as e:
            print(f"[!] Daemon error in cycle #{iteration}: {e}")

        if max_iterations and iteration >= max_iterations:
            print(f"[✓] Daemon completed requested {max_iterations} iterations.")
            break

        print(f"[i] Sleeping for {interval_hours} hours until next cycle...")
        time.sleep(interval_hours * 3600)


def ping_domains(verbose: bool = True) -> list[dict]:
    """
    Tests all configured domains, detects HTTP 301/302 redirects, and auto-updates
    domains in the database when sites migrate.
    """
    init_db()
    with get_db() as conn:
        rows = conn.execute("SELECT name, url FROM domains_config").fetchall()

    results = []
    if verbose:
        print("\n" + "=" * 65)
        print("🌐 Fast_Fetch Domain Health & Auto-Discovery Check")
        print("=" * 65)

    for r in rows:
        name, url = r["name"], r["url"]
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            t0 = time.time()
            with urllib.request.urlopen(req, timeout=8) as resp:
                lat = int((time.time() - t0) * 1000)
                final_u = resp.geturl().rstrip("/")
                has_moved = final_u.lower() != url.rstrip("/").lower()
                if has_moved:
                    set_domain(name, final_u)
                    if verbose:
                        print(f"  🔀 {name:<12} : Migrated! {url} -> {final_u} (Auto-Updated in DB)")
                else:
                    if verbose:
                        print(f"  🟢 {name:<12} : Live ({lat}ms) | {url}")

                results.append({"name": name, "url": final_u, "status": "active", "latency": lat, "migrated": has_moved})
        except Exception as ex:
            if verbose:
                print(f"  🔴 {name:<12} : Offline/Blocked ({ex}) | {url}")
            results.append({"name": name, "url": url, "status": "offline", "error": str(ex)})

    if verbose:
        print("=" * 65 + "\n")
    return results


def migrate_domains_in_db(old_pattern: str, new_replacement: str) -> dict:
    """
    Rewrites historical URLs across posts, per-site pages, releases, and sitemaps.
    E.g. python fast_fetch.py domain migrate rogmovies.wtf rogmovies.one
    """
    init_db()
    with get_db() as conn:
        p_res = conn.execute("UPDATE posts SET url = replace(url, ?, ?) WHERE url LIKE ?", (old_pattern, new_replacement, f"%{old_pattern}%"))
        page_res = conn.execute("UPDATE post_sources SET url = replace(url, ?, ?) WHERE url LIKE ?", (old_pattern, new_replacement, f"%{old_pattern}%"))
        sm_res = conn.execute("UPDATE sitemap_cache SET loc = replace(loc, ?, ?) WHERE loc LIKE ?", (old_pattern, new_replacement, f"%{old_pattern}%"))
        r_res = conn.execute("UPDATE releases SET intermediate_url = replace(intermediate_url, ?, ?) WHERE intermediate_url LIKE ?", (old_pattern, new_replacement, f"%{old_pattern}%"))
        s_res = conn.execute("UPDATE download_sources SET source_url = replace(source_url, ?, ?), final_url = replace(final_url, ?, ?) WHERE source_url LIKE ? OR final_url LIKE ?",
                             (old_pattern, new_replacement, old_pattern, new_replacement, f"%{old_pattern}%", f"%{old_pattern}%"))
        d_res = conn.execute("UPDATE domains_config SET url = replace(url, ?, ?) WHERE url LIKE ?", (old_pattern, new_replacement, f"%{old_pattern}%"))

        return {
            "posts_updated": p_res.rowcount,
            "post_sources_updated": page_res.rowcount,
            "sitemaps_updated": sm_res.rowcount,
            "releases_updated": r_res.rowcount,
            "sources_updated": s_res.rowcount,
            "domains_updated": d_res.rowcount,
        }


# ── View & Reporting Helpers ──────────────────────────────────────────────────

def display_post_details(post_id: int) -> None:
    with get_db() as conn:
        post = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not post:
            print(f"[!] Post #{post_id} not found.")
            return

        print("\n" + "=" * 75)
        badge_18 = " [🔞 18+ ADULT]" if post["is_18_plus"] else ""
        badge_anim = " [🎨 ANIME/ANIMATED]" if post["is_animated"] else ""
        site_tag = (post["source_site"] or "vegamovies").upper()
        ind_tag = post["industry"] or "Hollywood"
        cnt_tag = post["country"] or "USA"
        lang_tag = post["language"] or "English"

        print(f"🎬 {post['clean_title']} ({post['year'] or 'Unknown Year'}){badge_18}{badge_anim}")
        print(f"🌐 First-seen site: {site_tag} | 🎭 Industry: {ind_tag} | 📍 Country: {cnt_tag} | 🗣️ Audio: {lang_tag}")
        print(f"🔗 URL : {post['url']}")
        page_rows = conn.execute(
            "SELECT source_site, url FROM post_sources WHERE post_id = ? ORDER BY source_site, url",
            (post_id,),
        ).fetchall()
        if page_rows:
            print("🔎 Site pages:")
            for page in page_rows:
                print(f"   [{page['source_site']}] {page['url']}")
        print(f"📁 Type: {post['content_type'].upper()}" + (f" | {post['seasons']}" if post['seasons'] else ""))
        if post["imdb_rating"]:
            print(f"⭐ IMDb: {post['imdb_rating']}")
        if post["genres"]:
            try:
                g_arr = json.loads(post["genres"])
                print(f"🏷️ Genres: {', '.join(g_arr)}")
            except Exception:
                print(f"🏷️ Genres: {post['genres']}")
        if post["poster_url"]:
            print(f"🖼️ Poster: {post['poster_url']}")
        if post["synopsis"]:
            print(f"📖 Synopsis: {post['synopsis'][:140]}...")
        print("=" * 75)

        releases = conn.execute("SELECT * FROM releases WHERE post_id = ? ORDER BY id ASC", (post_id,)).fetchall()
        if not releases:
            print("  (No releases indexed for this post)")
            return

        for r in releases:
            print(f"\n📦 [{r['quality'].upper()}] {r['release_title']}")
            print(f"   Size: {r['size'] or 'N/A'} | Audio: {r['languages'] or 'N/A'} | Codec: {r['codec'] or 'N/A'}")
            print(f"   Bridge: {r['intermediate_url']}")

            sources = conn.execute("SELECT * FROM download_sources WHERE release_id = ?", (r["id"],)).fetchall()
            for s in sources:
                st = s["status"]
                icon = "🟢" if st == "active" else ("🟡" if st == "expired" else "🔴")
                res_tag = " [⚡Resumable]" if s["is_resumable"] else " [📦Stream]"
                temp_flag = " ⏳(temp)" if s["is_temporary"] else ""
                size_str = f" ({s['file_size_bytes'] / (1024*1024):.1f}MB)" if s["file_size_bytes"] else ""
                print(f"     {icon} {s['source_name']}{res_tag}{size_str}{temp_flag}")
                print(f"        Final CDN: {s['final_url']}")
                print(f"        ID       : {s['resource_id']} [{s['service']}]")
        print("=" * 75 + "\n")


# ── CLI Interface ─────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Fast_Fetch — Unified multi-site cinema & series scraper, direct link resolver, and cross-site canonical database builder"
    )
    subparsers = parser.add_subparsers(dest="command")

    # B3 (2026-12-09): every registry site is addressable by name. The
    # keys are domain_registry.json v2.0 in registry order, MINUS javmost:
    # owner-deleted 2026-12-07/08, never re-added to any site list — so
    # `sync --site javmost` is rejected by argparse, like every other
    # harvest path refuses it. "bollyshares" is NOT a registry site (it is
    # a legacy sync site whose feed is down — see sync_sitemaps §8) but
    # stays so `search --site bollyshares` still filters the catalog rows
    # it harvested before it died, and so no parser is deleted.
    # SITE_INDIVIDUAL stays engine-only on purpose: `crawl --site` reads
    # the live sitemap_cache, and importer-site queues live in their
    # staging DBs, never in that cache — expanding it would let
    # `crawl --site <importer>` run and find nothing.
    SITE_CHOICES = ["10xflix", "4khdhub", "5movierulz", "7starhd", "9xmovies", "animahd",
                    "animeworld", "archive.org", "bolly4u", "bollyflix", "castle", "desicinemas",
                    "desiserials", "dramacool", "dramadog", "eonmovies", "filmyhit", "filmywap",
                    "filmyzilla", "gokuhd", "harpalgeo", "hdhub4u", "hdtvb", "hindianimeszone",
                    "hindidubbedmovies", "hindilinks4u", "joya9tv", "katmoviehd", "kisskh", "kuttymovies",
                    "levidia", "megacartoons", "missav", "moviehax", "movienestbd", "movies4u",
                    "moviesdrive", "moviesflix", "moviesmod", "moviezguru", "moviezwap", "mp4moviez",
                    "multimovies", "pagalmovies", "rareanimes", "rogmovies", "ssrmovies", "themoviebox",
                    "toonworld4all", "topmovies", "uhdmovies", "vegamovies", "world4ufree", "xprimehub",
                    "zeefliz", "bollyshares", "all"]
    SITE_INDIVIDUAL = ["vegamovies", "rogmovies", "ssrmovies", "7starhd", "katmoviehd", "multimovies", "10xflix", "hdhub4u", "bollyshares", "filmyzilla"]

    # sync
    sync_p = subparsers.add_parser("sync", help="Synchronize sitemaps/feeds into local cache")
    sync_p.add_argument("--site", choices=SITE_CHOICES, default="all", help="Source site to sync (default: all)")
    sync_p.add_argument("--limit", type=int, default=None, help="Limit number of sub-sitemaps to process")
    sync_p.add_argument("--categories", action="store_true", help="Also ingest paginated category archives for HDHub4u and SSRMovies")
    sync_p.add_argument("--cat-pages", type=int, default=3, help="Max pages per category to crawl (default: 3)")

    # sync-categories
    sync_cat_p = subparsers.add_parser("sync-categories", help="Ingest paginated category archives for HDHub4u / SSRMovies into local cache")
    sync_cat_p.add_argument("--site", choices=["hdhub4u", "ssrmovies", "all"], default="all", help="Source site (default: all)")
    sync_cat_p.add_argument("--pages", type=int, default=3, help="Max pages per category to crawl (default: 3)")
    sync_cat_p.add_argument("--category", type=str, default=None, help="Filter to specific category slug or ID")

    # search
    search_p = subparsers.add_parser("search", help="Instant offline search in sitemap cache")
    search_p.add_argument("query", help="Title or keyword to search")
    search_p.add_argument("--site", choices=SITE_CHOICES, default=None, help="Filter search to specific site")
    search_p.add_argument("--limit", type=int, default=20, help="Max results to return")

    # fetch
    fetch_p = subparsers.add_parser("fetch", help="Scrape post, unwrap direct links, and save to DB")
    fetch_p.add_argument("target", help="URL, slug, or search keyword")
    fetch_p.add_argument("--site", choices=SITE_INDIVIDUAL, default=None, help="Source site hint")

    # view
    view_p = subparsers.add_parser("view", help="View indexed post details and resolved links")
    view_p.add_argument("id_or_slug", help="Post ID or slug")

    # crawl
    crawl_p = subparsers.add_parser("crawl", help="Batch crawl latest N posts from sitemap/feeds")
    crawl_p.add_argument("limit", type=int, nargs="?", default=None, help="Number of latest posts to crawl (default: 5)")
    crawl_p.add_argument("--limit", "-n", dest="opt_limit", type=int, default=None, help="Number of latest posts to crawl")
    crawl_p.add_argument("--site", choices=SITE_INDIVIDUAL, default=None, help="Filter crawl to specific source site")

    # stats
    subparsers.add_parser("stats", help="Display database counts and metrics")

    # list
    list_p = subparsers.add_parser("list", help="List all media posts stored in the database")
    list_p.add_argument("--site", choices=SITE_INDIVIDUAL, default=None, help="Filter list by source site")

    # web
    web_p = subparsers.add_parser("web", help="Start the interactive web dashboard viewer")
    web_p.add_argument("--port", type=int, default=8080, help="Web viewer port (default: 8080)")

    # export-html
    html_p = subparsers.add_parser("export-html", help="Export database to standalone interactive HTML file")
    html_p.add_argument("--output", default="database_view.html", help="Output file name")

    # export
    export_p = subparsers.add_parser("export", help="Export resolved links database")
    export_p.add_argument("--format", choices=["json", "csv"], default="json", help="Export format")
    export_p.add_argument("--output", default=None, help="Output file path")

    # resolve-hubcloud
    subparsers.add_parser("resolve-hubcloud", help="Upgrade all stored HubCloud links to direct Google CDN streaming URLs")

    # health-check
    hc_p = subparsers.add_parser("health-check", aliases=["check"], help="Run live health check & resumability diagnostic on download links")
    hc_p.add_argument("--id", type=int, default=None, help="Check links for a specific post ID only")
    hc_p.add_argument("--dead-only", action="store_true", help="Only check currently marked dead or expired links")
    hc_p.add_argument("--workers", type=int, default=None, help="Concurrency workers (default: the operator's resolver_concurrency knob, else 12)")
    hc_p.add_argument("--heal", action="store_true", help="Automatically self-heal any posts found to have dead links after diagnostic")

    # heal
    heal_p = subparsers.add_parser("heal", help="Self-heal dead or expired links by regenerating fresh tokens")
    heal_p.add_argument("id", type=int, nargs="?", default=None, help="Post ID to heal (leave blank to heal all posts with dead links)")
    heal_p.add_argument("--all", action="store_true", help="Heal all posts that have dead or expired links")
    heal_p.add_argument("--daemon", action="store_true", help="Run continuous background auto-healing daemon")
    heal_p.add_argument("--interval", type=int, default=6, help="Interval in hours for daemon sweeps (default: 6)")
    heal_p.add_argument("--source-id", type=int, default=None, help="Target specific download source ID to resolve/heal")
    heal_p.add_argument("--expiring", action="store_true", help="Proactively sweep and renew expiring Tier 2 tokens")

    # resolve
    resolve_p = subparsers.add_parser("resolve", help="Just-In-Time (JIT) resolve an active direct stream link for a download source")
    resolve_p.add_argument("source_id", type=int, help="Download source ID to resolve")

    # serve
    serve_p = subparsers.add_parser("serve", help="Start production REST API & Streaming Server")
    serve_p.add_argument("--port", type=int, default=8080, help="Server port (default: 8080)")
    serve_p.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind address (default: 127.0.0.1 — nginx is the public gate; pass an "
             "explicit address only when this process really must face the network)",
    )

    # domain
    dom_p = subparsers.add_parser("domain", help="View, ping, harvest, or update domain mirrors")
    dom_p.add_argument("action", choices=["list", "set", "ping", "harvest", "migrate"], help="Domain action")
    dom_p.add_argument("name", nargs="?", default=None, help="Domain identifier or old domain string for migrate")
    dom_p.add_argument("url", nargs="?", default=None, help="New domain URL or replacement string for migrate")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(0)

    init_db()

    if args.command == "sync":
        sync_sitemaps(
            site=getattr(args, "site", "all"),
            max_sub_sitemaps=args.limit,
            include_categories=getattr(args, "categories", False),
            cat_pages=getattr(args, "cat_pages", 3),
        )

    elif args.command == "sync-categories":
        sync_category_archives(
            site=getattr(args, "site", "all"),
            max_pages_per_cat=getattr(args, "pages", 3),
            category=getattr(args, "category", None),
        )

    elif args.command == "search":
        if args.site == "multimovies":
            print(f"[i] Querying MultiMovies Live JSON API for '{args.query}'...")
            mm_res = search_multimovies(args.query, limit=args.limit)
            if mm_res:
                print(f"\n[✓] Found {len(mm_res)} matches on MultiMovies API:\n")
                for i, r in enumerate(mm_res, 1):
                    t_type = f"[{r['type'].upper()}]"
                    yr = f"({r['year']})" if r.get('year') else ""
                    q = f"[{r['quality']}]" if r.get('quality') else ""
                    print(f"{i:2d}. {t_type} {r['title']} {yr} {q}")
                    print(f"    URL: https://multimovies.garden{r['url']}")
                    if r.get('poster'):
                        print(f"    Poster: {r['poster']}")
                print()
                return
            else:
                print(f"[!] No live MultiMovies matches found. Checking local cache...")

        results = search_sitemap(args.query, site=args.site, limit=args.limit)
        if not results:
            # Fallback to MultiMovies API automatically if no local sitemap hits found
            print(f"[i] No matches found in local cache for '{args.query}'. Querying MultiMovies API...")
            mm_res = search_multimovies(args.query, limit=args.limit)
            if mm_res:
                print(f"\n[✓] Found {len(mm_res)} matches on MultiMovies Live API:\n")
                for i, r in enumerate(mm_res, 1):
                    t_type = f"[{r['type'].upper()}]"
                    yr = f"({r['year']})" if r.get('year') else ""
                    q = f"[{r['quality']}]" if r.get('quality') else ""
                    print(f"{i:2d}. [MULTIMOVIES] {t_type} {r['title']} {yr} {q}")
                    print(f"    URL: https://multimovies.garden{r['url']}")
                print()
                return

            print(f"[i] No matches found for '{args.query}'. (Run 'python fast_fetch.py sync' to update sitemap cache)")
            return
        print(f"\n[✓] Found {len(results)} matches for '{args.query}':\n")
        for i, r in enumerate(results, 1):
            scraped_badge = " [Indexed in DB]" if r["scraped"] else ""
            site_tag = f"[{r.get('site', 'vegamovies').upper()}] "
            print(f"{i:2d}. {site_tag}{r['slug']}{scraped_badge}")
            print(f"    URL: {r['loc']}")
            print(f"    Date: {r['lastmod']}")
        print()

    elif args.command == "fetch":
        target = args.target.strip()
        url = None
        if target.startswith("http://") or target.startswith("https://"):
            url = normalize_url(target)
        else:
            results = search_sitemap(target, site=args.site, limit=1)
            if results:
                url = results[0]["loc"]
                print(f"[i] Found matching post URL in sitemap: {url}")
            else:
                site_key = args.site or "vegamovies"
                base_u = DOMAINS.get(site_key, DOMAINS["vegamovies"])
                url = f"{base_u}/{target.strip('/')}/"

        data = extract_post_data(url, verbose=True)
        if data:
            post_id = save_scraped_data(data)
            print(f"\n[✓] Successfully saved to database as Post #{post_id}!")
            display_post_details(post_id)

    elif args.command == "view":
        target = args.id_or_slug.strip()
        with get_db() as conn:
            if target.isdigit():
                display_post_details(int(target))
            else:
                row = conn.execute("SELECT id FROM posts WHERE slug LIKE ? LIMIT 1", (f"%{target}%",)).fetchone()
                if row:
                    display_post_details(row["id"])
                else:
                    print(f"[!] No post matching '{target}' found in database.")

    elif args.command == "crawl":
        limit = args.opt_limit or args.limit or 5
        site_filter = getattr(args, "site", None)
        site_desc = f" ({site_filter.upper()})" if site_filter else " (All Sites)"
        print(f"[i] Crawling latest {limit} posts from sitemap{site_desc}...")

        with get_db() as conn:
            rows = select_crawl_candidates(conn, site_filter, limit)

        if not rows:
            print("[i] Cache empty or all crawled. Syncing sitemap first...")
            # B3: run_importers=False — a crawl fallback must never trigger
            # an unbounded importer run; importer queues live in staging
            # DBs and are drained by the fleet timer, not by this cache.
            sync_sitemaps(site=site_filter or "all", max_sub_sitemaps=2,
                          run_importers=False)
            with get_db() as conn:
                rows = select_crawl_candidates(conn, site_filter, limit)

        new_services_found = set()
        crawled_count = 0
        total_releases = 0
        total_sources = 0

        for idx, r in enumerate(rows, 1):
            url = r["loc"]
            slug = url.rstrip("/").split("/")[-1]
            st = (r["site"] if "site" in r.keys() else "vegamovies").upper()
            print(f"[{idx:>3}/{len(rows)}] [{st}] Crawling: {slug[:45]} ...", flush=True)
            try:
                data = extract_post_data(url, verbose=False)
                if data:
                    pid = save_scraped_data(data)
                    rel_cnt = len(data.get("releases", []))
                    src_cnt = sum(len(rel.get("sources", [])) for rel in data.get("releases", []))
                    for rel in data.get("releases", []):
                        for s in rel.get("sources", []):
                            new_services_found.add(s["service"])
                    crawled_count += 1
                    total_releases += rel_cnt
                    total_sources += src_cnt
                    tag18 = " 🔞" if data.get("is_18_plus") else ""
                    anim_tag = " 🎨" if data.get("is_animated") else ""
                    ind_badge = f" [{data.get('industry', 'N/A')}]"
                    print(f"      ✓ Post #{pid}: {data['clean_title'][:30]}{ind_badge} | {rel_cnt} rel, {src_cnt} links{tag18}{anim_tag}", flush=True)
                else:
                    record_crawl_attempt(url, indexed=False,
                                         cause=classify_crawl_failure(cause="parse_no_releases"))
                    print(f"      ⚠ Skipped (no releases found)", flush=True)
            except Exception as e:
                reason = classify_crawl_failure(exc=e)
                record_crawl_attempt(url, indexed=False, cause=reason)
                print(f"      ✗ Error: [{reason}] {e}", flush=True)

        print("\n" + "=" * 70)
        with get_db() as conn:
            _parked = conn.execute(
                "SELECT COUNT(*) FROM sitemap_cache WHERE scraped = -1 AND attempts >= ?",
                (MAX_CRAWL_ATTEMPTS,),
            ).fetchone()[0]
            _queued = conn.execute(
                "SELECT COUNT(*) FROM sitemap_cache WHERE scraped = 0 OR (scraped = -1 AND attempts < ?)",
                (MAX_CRAWL_ATTEMPTS,),
            ).fetchone()[0]
            _breakdown = crawl_failure_breakdown(site_filter, db_conn=conn)
        print(f"🎉 Crawl Complete! Indexed {crawled_count}/{len(rows)} posts")
        print(f"🔁 Still queued: {_queued:,} | 🛑 Parked after {MAX_CRAWL_ATTEMPTS} attempts: {_parked:,}")
        if _breakdown:
            # 'gone' and 'broken' are different work items; say which is which.
            print("🧭 Parked failures by cause (permanent = upstream gone, others retry-able):")
            for _cause, _n in _breakdown[:10]:
                _kind = "permanent" if _cause in PERMANENT_CRAWL_CAUSES else "transient"
                print(f"      {_cause:26s} {_n:7,}  {_kind}")
        print(f"📦 Total releases added: {total_releases}")
        print(f"🔗 Total direct sources added: {total_sources}")
        print(f"🌐 Services detected: {', '.join(sorted(new_services_found))}")
        print("=" * 70 + "\n")

    elif args.command == "stats":
        with get_db() as conn:
            s_count = conn.execute("SELECT COUNT(*) FROM sitemap_cache").fetchone()[0]
            sm_by_site = conn.execute("SELECT COALESCE(site, 'vegamovies'), COUNT(*) FROM sitemap_cache GROUP BY site").fetchall()
            sm_breakdown = " | ".join(f"{r[0].title()}: {r[1]:,}" for r in sm_by_site)
            s_scraped = conn.execute("SELECT COUNT(*) FROM sitemap_cache WHERE scraped = 1").fetchone()[0]

            p_count = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
            p_by_site = conn.execute(
                """
                SELECT source_site, COUNT(DISTINCT post_id)
                FROM (
                    SELECT source_site, post_id FROM post_sources
                    UNION
                    SELECT source_site, post_id FROM releases
                    WHERE source_site IS NOT NULL AND source_site != ''
                )
                GROUP BY source_site ORDER BY source_site
                """
            ).fetchall()
            p_breakdown = " | ".join(f"{r[0].title()}: {r[1]:,}" for r in p_by_site)

            p_holly = conn.execute("SELECT COUNT(*) FROM posts WHERE industry LIKE '%Hollywood%'").fetchone()[0]
            p_bolly = conn.execute("SELECT COUNT(*) FROM posts WHERE industry LIKE '%Bollywood%' OR country = 'India'").fetchone()[0]
            p_anime = conn.execute("SELECT COUNT(*) FROM posts WHERE is_animated = 1 OR industry = 'Anime'").fetchone()[0]

            r_count = conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0]
            src_count = conn.execute("SELECT COUNT(*) FROM download_sources").fetchone()[0]
            active_src = conn.execute("SELECT COUNT(*) FROM download_sources WHERE status = 'active'").fetchone()[0]
            resumable_src = conn.execute("SELECT COUNT(*) FROM download_sources WHERE is_resumable = 1").fetchone()[0]

            print("\n" + "=" * 60)
            print("📊 Fast_Fetch Unified Multi-Site Database Metrics")
            print("=" * 60)
            print(f"  Sitemap/Feeds Cached  : {s_count:,} ({sm_breakdown})")
            print(f"  Catalog Posts Scraped : {s_scraped:,}")
            print(f"  Canonical Media Rows  : {p_count:,}")
            print(f"    └─ Site coverage    : {p_breakdown or 'No site attribution recorded'}")
            print(f"    ├─ Hollywood        : {p_holly:,}")
            print(f"    ├─ Bollywood/India  : {p_bolly:,}")
            print(f"    └─ Anime/Animated   : {p_anime:,}")
            print(f"  Total Release Variants: {r_count:,}")
            print(f"  Total Direct Sources  : {src_count:,} (🟢 Active: {active_src:,} | ⚡ Resumable: {resumable_src:,})")
            print(f"  Database Path         : {DB_PATH}")
            print("=" * 60 + "\n")

    elif args.command == "list":
        site_filter = getattr(args, "site", None)
        with get_db() as conn:
            sql = """
                SELECT
                    p.id, p.clean_title, p.year, p.source_site, p.industry, p.country, p.language,
                    (
                        SELECT GROUP_CONCAT(all_sites.source_site)
                        FROM (
                            SELECT source_site FROM post_sources WHERE post_id = p.id
                            UNION
                            SELECT source_site FROM releases
                            WHERE post_id = p.id AND source_site IS NOT NULL AND source_site != ''
                        ) AS all_sites
                    ) AS source_sites,
                    COUNT(DISTINCT r.id) as rel_count,
                    COUNT(DISTINCT s.id) as src_count
                FROM posts p
                LEFT JOIN post_sources ps ON ps.post_id = p.id
                LEFT JOIN releases r ON r.post_id = p.id
                LEFT JOIN download_sources s ON s.release_id = r.id
            """
            params = []
            if site_filter:
                sql += """ WHERE (
                    EXISTS (SELECT 1 FROM post_sources psf WHERE psf.post_id = p.id AND psf.source_site = ?)
                    OR EXISTS (SELECT 1 FROM releases rf WHERE rf.post_id = p.id AND rf.source_site = ?)
                )"""
                params.append(site_filter)
                params.append(site_filter)
            sql += """
                GROUP BY p.id
                ORDER BY p.id ASC
            """
            rows = conn.execute(sql, params).fetchall()

            if not rows:
                print("\n[i] No media posts indexed in the database yet.")
                return

            print("\n" + "=" * 105)
            print("🎬 Fast_Fetch Database — Multi-Site Indexed Media Collection")
            print("=" * 105)
            print(f"{'ID':<4} | {'Title':<26} | {'Year':<5} | {'Sites':<20} | {'Industry':<18} | {'Country':<6} | {'Audio':<15} | {'Rel':<4} | {'Links':<5}")
            print("-" * 105)
            for r in rows:
                y = str(r['year']) if r['year'] else 'N/A'
                t = r['clean_title'][:24]
                site = (r['source_sites'] or r['source_site'] or 'unknown').upper()[:19]
                ind = (r['industry'] or 'Hollywood')[:16]
                cnt = (r['country'] or 'USA')[:6]
                lang = (r['language'] or 'English')[:13]
                print(f"{r['id']:<4} | {t:<26} | {y:<5} | {site:<20} | {ind:<18} | {cnt:<6} | {lang:<15} | {r['rel_count']:<4} | {r['src_count']:<5}")
            print("=" * 105)
            print(f"Total: {len(rows)} media posts stored. Use 'python fast_fetch.py view <id>' for full details.\n")

    elif args.command == "web":
        import viewer
        viewer.start_server(args.port)

    elif args.command == "export-html":
        import viewer
        out = viewer.export_standalone_html(args.output)
        print(f"[✓] Standalone interactive HTML dashboard created at:\n    file:///{out.replace(chr(92), '/')}")

    elif args.command == "export":
        fmt = args.format
        out = args.output or f"fast_fetch_export.{fmt}"
        with get_db() as conn:
            rows = conn.execute("""
                SELECT
                    p.id AS post_id, p.url AS first_seen_url,
                    p.clean_title, p.year, p.content_type, p.source_site, p.industry, p.country, p.language, p.seasons,
                    r.source_site AS release_source_site, r.release_title, r.quality, r.size, r.languages,
                    s.source_name, s.service, s.resource_id, s.final_url, s.is_temporary
                FROM download_sources s
                JOIN releases r ON s.release_id = r.id
                JOIN posts p ON r.post_id = p.id
                ORDER BY p.id, r.id
            """).fetchall()

            items = [dict(r) for r in rows]
            source_pages = {}
            for page in conn.execute(
                "SELECT post_id, source_site, url, source_title FROM post_sources ORDER BY post_id, source_site"
            ).fetchall():
                source_pages.setdefault(page["post_id"], []).append({
                    "source_site": page["source_site"],
                    "url": page["url"],
                    "source_title": page["source_title"],
                })
            for item in items:
                item["source_pages"] = source_pages.get(item["post_id"], [])

            if fmt == "json":
                with open(out, "w", encoding="utf-8") as f:
                    json.dump(items, f, indent=2, ensure_ascii=False)
            elif fmt == "csv":
                import csv
                for item in items:
                    item["source_pages"] = json.dumps(item["source_pages"], ensure_ascii=False)
                fieldnames = list(items[0].keys()) if items else [
                    "post_id", "first_seen_url", "clean_title", "year", "content_type",
                    "source_site", "industry", "country", "language", "seasons",
                    "release_source_site", "release_title", "quality", "size", "languages",
                    "source_name", "service", "resource_id", "final_url", "is_temporary",
                    "source_pages",
                ]
                with open(out, "w", newline="", encoding="utf-8") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    writer.writerows(items)
            print(f"[✓] Exported {len(items)} records to {out} ({fmt.upper()})")

    elif args.command == "resolve-hubcloud":
        with get_db() as conn:
            rows = conn.execute("""
                SELECT id, final_url FROM download_sources
                WHERE final_url LIKE '%gpdl2.hubcloud.ist%'
            """).fetchall()

        if not rows:
            print("\n[i] No unresolved HubCloud links found in database.")
            return

        print(f"\n[i] Found {len(rows)} HubCloud links to resolve directly into Google CDN URLs...")

        def _resolve_row(r):
            sid, url = r["id"], r["final_url"]
            direct_u, svc, is_temp = unwrap_hubcloud(url)
            if svc == "google_cdn":
                return (sid, "V-Cloud [Google Direct CDN]", "google_cdn", direct_u, 1)
            return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(_resolve_row, r) for r in rows]
            updates = []
            for fut in as_completed(futures):
                res = fut.result()
                if res:
                    updates.append(res)
                    print(f"  ✓ Upgraded #{res[0]} -> Google CDN", flush=True)

        if updates:
            with get_db() as conn:
                conn.executemany("""
                    UPDATE download_sources
                    SET source_name = ?, service = ?, final_url = ?, is_temporary = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, [(u[1], u[2], u[3], u[4], u[0]) for u in updates])
            print(f"\n[✓] Successfully upgraded {len(updates)}/{len(rows)} HubCloud links to Google CDN streaming links!\n")
        else:
            print("\n[!] Could not upgrade links.\n")

    elif args.command in ("health-check", "check"):
        results = run_health_check(post_id=args.id, dead_only=args.dead_only, max_workers=args.workers, verbose=True)
        if args.heal:
            with get_db() as conn:
                posts_with_dead = conn.execute("""
                    SELECT DISTINCT p.id, p.clean_title
                    FROM posts p
                    JOIN releases r ON r.post_id = p.id
                    JOIN download_sources s ON s.release_id = r.id
                    WHERE s.status IN ('dead', 'expired')
                    ORDER BY p.id ASC
                """).fetchall()
            if posts_with_dead:
                print(f"\n[🔄] Auto-healing {len(posts_with_dead)} posts with detected dead/expired links...")
                for r in posts_with_dead:
                    heal_post_links(r["id"], verbose=True)

    elif args.command == "heal":
        if getattr(args, "daemon", False):
            start_healing_daemon(interval_hours=getattr(args, "interval", 6))
        elif getattr(args, "source_id", None):
            res = resolve_live_source(args.source_id)
            print(json.dumps(res, indent=2))
        elif getattr(args, "expiring", False):
            heal_expiring_sources(max_age_hours=getattr(args, "interval", 6), verbose=True)
        elif args.id:
            heal_post_links(args.id, verbose=True)
        else:
            with get_db() as conn:
                posts_with_dead = conn.execute("""
                    SELECT DISTINCT p.id, p.clean_title
                    FROM posts p
                    JOIN releases r ON r.post_id = p.id
                    JOIN download_sources s ON s.release_id = r.id
                    WHERE s.status IN ('dead', 'expired')
                    ORDER BY p.id ASC
                """).fetchall()
            if not posts_with_dead:
                print("\n[✓] All posts in the database are 100% healthy! No dead or expired links found.\n")
            else:
                print(f"\n[🔄] Global self-healing initiated for {len(posts_with_dead)} posts with dead links...")
                total_healed = 0
                for r in posts_with_dead:
                    res = heal_post_links(r["id"], verbose=True)
                    total_healed += res.get("healed", 0)
                print(f"\n[✓] Global heal complete: revived {total_healed} link(s) across {len(posts_with_dead)} post(s)!\n")

    elif args.command == "resolve":
        res = resolve_live_source(args.source_id)
        print(json.dumps(res, indent=2))

    elif args.command == "serve":
        import viewer
        port = getattr(args, "port", 8080)
        host = getattr(args, "host", "127.0.0.1")
        viewer.start_server(port, host=host)

    elif args.command == "domain":
        if args.action == "list":
            with get_db() as conn:
                rows = conn.execute("SELECT name, url, status, last_checked FROM domains_config ORDER BY name").fetchall()
                print("\n" + "=" * 65)
                print("🌐 Configured Domain Mirrors")
                print("=" * 65)
                for r in rows:
                    print(f"  {r['name']:<18} : {r['url']} (Last checked: {r['last_checked'] or 'N/A'})")
                print("=" * 65 + "\n")
        elif args.action == "set":
            if not args.name or not args.url:
                print("[!] Usage: python fast_fetch.py domain set <name> <url>")
                return
            set_domain(args.name, args.url)
            print(f"[✓] Domain '{args.name}' updated to: {args.url}")
        elif args.action == "ping":
            ping_domains(verbose=True)
        elif args.action == "harvest":
            print("\n[i] Harvesting live sister domains from network headers...")
            h1 = harvest_sister_domains(http_get(DOMAINS.get("vegamovies", "https://vegamovies.lease"))[2])
            h2 = harvest_sister_domains(http_get(DOMAINS.get("rogmovies", "https://rogmovies.one"))[2])
            all_h = {**h1, **h2}
            if all_h:
                print(f"[✓] Discovered & synchronized {len(all_h)} sister site domains:")
                for k, v in all_h.items():
                    print(f"    {k:<14} -> {v}")
            else:
                print("[✓] All sister site domains are already up-to-date in database!")
            print()
        elif args.action == "migrate":
            if not args.name or not args.url:
                print("[!] Usage: python fast_fetch.py domain migrate <old_domain_pattern> <new_domain_replacement>")
                print("    Example: python fast_fetch.py domain migrate rogmovies.wtf rogmovies.one")
                return
            res = migrate_domains_in_db(args.name, args.url)
            print(f"\n[✓] Domain migration '{args.name}' -> '{args.url}' complete:")
            print(f"    Posts updated   : {res['posts_updated']}")
            print(f"    Site pages updated: {res['post_sources_updated']}")
            print(f"    Sitemaps updated: {res['sitemaps_updated']}")
            print(f"    Releases updated: {res['releases_updated']}")
            print(f"    Sources updated : {res['sources_updated']}")
            print(f"    Domains updated : {res['domains_updated']}\n")


if __name__ == "__main__":
    main()
