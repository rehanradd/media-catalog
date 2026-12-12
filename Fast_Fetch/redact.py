#!/usr/bin/env python3
"""
Fast_Fetch/redact.py — the public edge's deny-by-default projection layer.
═══════════════════════════════════════════════════════════════════════════
Everything the outside world may see is assembled here, in one place, so that
"what leaves the server" is a single list a reviewer can read — not a grep.

Three mechanisms, deliberately:

1. ``project(row, view)``  — allowlist by OUTPUT key. A row straight from
   ``SELECT *`` contributes nothing until a key is named in ``VIEWS[view]``, so
   adding a column to the ledger cannot publish itself. This is the only
   guarantee that survives a schema change nobody reviewed.
2. ``scrub(obj)``          — recursive deny-list, for the nested responses
   (work detail, play bundle) that are assembled by hand. Structural defence in
   depth; ``test_redact`` asserts scrub is already a no-op on those payloads.
3. ``assert_clean(text, needles)`` — sentinel scan. A value can escape under a
   renamed key; only a text search for the known site slugs and hoster names
   catches that.

Provenance itself is never lost: the ledger (``posts.source_site``,
``download_sources.service|source_name|source_url|final_url``, ``post_sources``,
``sitemap_cache.loc``) keeps recording it, unchanged, for healing and audit.
What changes is that it stops leaving the server as readable meaning.

Honest limits — this is metadata suppression, not access control:
  * ``/api/v1/stream`` and ``/api/v1/art`` are 302 redirectors, so a network
    trace shows the upstream host. The user's own eyes, the UI text, the API
    payloads and the shared catalog do not. Streaming bytes through this VM was
    rejected on load grounds; the redirect keeps upstream hosts out of the
    interface for zero per-byte cost.
  * Someone who decompiles the APK or replays a capture can reconstruct
    upstreams. Deciding that is the owner's, and it is accepted: the goal is the
    ordinary-user experience plus closing the real business hole — a third party
    rebuilding our catalog into their own app or website from our API.
  * Server logs and the database keep provenance by design. Operator-only
    provenance is served on a separate localhost port (see viewer.py).

Stdlib only, like the rest of the backend.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import html
import json
import os
import re
import sqlite3
import struct
import time
import unicodedata
import urllib.parse
from pathlib import Path

import db_pragmas  # serve-path SQLite pragmas (Session 125)
import serve_gate  # proven-only serve gate (2026-12-11, default OFF)
import title_clean_fast as title_clean  # Rust when flagged, else title_clean

# ── the vocabulary that must never be public ─────────────────────────────────

#: Key names that carry provenance wherever they appear. ``project`` never
#: emits them (they are absent from every allowlist by construction); ``scrub``
#: removes them from hand-built trees; the tests forbid them outright.
PROVENANCE = frozenset({
    # which site
    "source_site", "site", "sites", "site_name", "site_slug",
    # which upstream page
    "url", "loc", "slug", "page_url", "page_title", "origin_url",
    "intermediate_url", "source_url", "final_url", "source_slug", "source_title",
    # which hoster
    "service", "source_name", "resource_id", "hoster", "mirror",
    # our own identity keys: ours to keep, nobody else's primary key to mirror
    "canonical_key", "work_key",
})

#: Free-text keys a user reads. These need value-level cleaning, not only
#: key-level denial: a scraped headline is
#: ``"Title (2001) 480p BluRay x264 [470MB] – Nexdrive.fit"``, so the site or
#: hoster name lives *inside* the label we want to show. Hiding the column while
#: printing its title would hide nothing.
TEXT_KEYS = frozenset({
    "title", "clean_title", "release_title", "synopsis", "label", "print_label",
    "quality_label", "season_title", "episode_title", "name", "display_title",
    "original_title", "work_title", "alias", "chapter_title", "detail",
    "page_title", "source_title",
    # A scene-group token is scraped text, not a controlled vocabulary: an
    # all-caps site brand inside a release label would otherwise leave here
    # verbatim and name the site a title came from.
    "release_group",
})

#: Words that legitimately appear in our own labels and must never be treated
#: as a provenance needle. The state-machine vocabulary belongs to the last
#: group: a scraper that stored `service = "resumable"` describes how the link
#: behaves, not who runs it, and naming it a brand would make every honest label
#: look like a leak.
GENERIC_TOKENS = frozenset({
    "direct", "cdn", "cloud", "drive", "downloads", "download", "stream",
    "streaming", "instant", "fast", "free", "server", "servers", "online",
    "player", "mirror", "mirrors", "file", "files", "video", "videos", "movie",
    "movies", "series", "season", "seasons", "episode", "episodes", "dual",
    "audio", "hindi", "tamil", "telugu", "english", "dubbed", "unofficial",
    "update", "updated", "added", "watch", "hq", "hd", "sd", "full", "high",
    "premium", "quality", "pack", "batch", "multi", "subs", "subtitle",
    "subtitles", "web", "series", "point", "break", "x264", "x265", "hevc",
    "avc", "dvdscr", "bluray", "webrip", "cam", "ts", "print", "first",
    "unknown", "resumable", "temporary", "expired", "active", "dead",
    "status", "state", "link", "links", "new", "none", "null",
    "drop", "schema", "version", "speed",
    "http", "https", "click", "page", "pages", "upstream", "upload", "share",
    "send", "support", "fonts", "gateway", "google", "github", "imdb", "api",
    "embed", "american",
    # Screenshot pass 2 (2026-11-30): "castle" is a scraper site slug AND a
    # plain English word in 133 posts' clean_title — the live API served
    # "Doraemon the Movie 2026: New Nobita and the of the Undersea Devil"
    # (post 54) with the word stripped at serve time because the site-text
    # needles carried it. A word that titles films is not a provenance
    # needle, whatever the ledger says — same bar as "american" above.
    "castle",
})

#: Image hosts we are willing to name in public. Art that is not already on one
#: of these is served through ``/api/v1/art`` so the upstream host stays ours to
#: see. Deliberately only third-party art CDNs, never a scraper's own domain.
PUBLIC_IMAGE_HOSTS = frozenset({
    "image.tmdb.org",
    "image.themoviedb.org",
    "www.themoviedb.org",
    "m.media-amazon.com",
    "assets-in.bmscdn.com",
    "i.ytimg.com",
    "encrypted-tbn0.gstatic.com",
    "occ-0-5264-3647.1.nflxso.net",
    "resizing.flixster.com",
})

#: Public *upload* buckets: anyone can push a file there, and the filenames come
#: from whoever pushed it — so the host names nothing while the path might. These
#: are direct only when the URL text carries no provenance token (see
#: :func:`_url_names_source`); ``PUBLIC_IMAGE_HOSTS`` paths are provider-minted
#: hashes, which is why that set needs no such test.
NEUTRAL_UPLOAD_HOSTS = frozenset({
    "i.imgur.com",
    "iili.io",
    "imgurworld.top",
    "catimages.org",
    "i.imageflix.cam",
})

#: Any subdomain of these is the same provider's own storage, so the host is
#: named by the provider rather than by whoever uploaded the file.
NEUTRAL_UPLOAD_DOMAINS = (
    ".googleusercontent.com",
)

#: Every token ``is_clean`` would flag in a public body, pre-lowered and
#: pre-length-filtered, kept as one alternation so the scan is a single pass and
#: does not rot when ``set_needles`` loads a wider registry.
_SOURCE_TOKEN_RE = None
_SOURCE_TOKEN_KEY = None


def _source_token_re():
    global _SOURCE_TOKEN_RE, _SOURCE_TOKEN_KEY
    current = _NEEDLES
    if _SOURCE_TOKEN_RE is not None and _SOURCE_TOKEN_KEY is current:
        return _SOURCE_TOKEN_RE
    _SOURCE_TOKEN_KEY = current
    _SOURCE_TOKEN_RE = re.compile(
        "|".join(re.escape(n) for n in sorted(current)) or r"(?!)"
    )
    return _SOURCE_TOKEN_RE


def _url_names_source(text: str) -> bool:
    """True when a neutral-host URL still prints one of our sources in its path."""
    return _source_token_re().search(str(text or "").lower()) is not None


#: Hoster/site tokens a public body must never contain, whatever key hides them.
#: ``site_needles()`` extends this with whatever the live data actually holds, so
#: the list cannot rot when a scraper is added.
BASE_NEEDLES = frozenset({
    "vegamovies", "rogmovies", "ssrmovies", "katmoviehd", "7starhd", "hdhub4u",
    "multimovies", "moviezguru", "rareanimes", "desicinemas", "9xmovies",
    "bolly4u", "filmyzilla", "10xflix", "hdtvb", "toonworld4all", "hindilinks4u",
    "pixeldrain", "vegadrive", "gamerxyt", "direct-cloud", "greenmotors",
    "hubcloud", "dropgalaxy", "clicknupload", "gdtot", "filepress", "fsl_r2",
    "megaup", "1fichier", "gofile", "vidout", "vidbolt", "vidrift", "vidbolt",
    "cineverse", "fastdl", "google_cdn", "movieshub", "short.ink", "vcloud",
    "mixdrop", "vidmoly", "bestx.stream", "dhtpre", "ryderjet", "morencius",
    "peytonepre", "movearnpre", "smoothpre", "nexdrive",
    # Added from the 109k-catalog sweep, where each of these was seen naming a
    # server inside a release label ("Make Me Tingle S01E01 Filmu", "… Vidzee
    # Mirror", "… Peachify Mirror", "The Judge Returns S01E01 IQSmart",
    # "… Stream Server GDMIRROR"). None of them occurs inside any real title in
    # the catalog (checked: 0 rows in `posts.clean_title`), which is the test a
    # plain English-shaped word has to pass before it may be deleted from copy.
    "filmu", "vidzee", "peachify", "iqsmart", "gdmirror", "filesforever",
    # The katmoviehd mirror family and the Google-Drive bridges, all seen naming
    # a server inside a label or a synopsis. The only two catalog titles that
    # contain "katmovie"/"gdrive" are themselves polluted headlines
    # ("Absolutely Anything 2015 BRRIP KATMOVIEHD Watch ONLINE", "Se7en 1995
    # Brrip x264 Gdrive"), so deleting them improves the text rather than
    # eating honest copy. "google drive" is a two-word hoster name: the phrase
    # never ends a real title, and `public_label` cannot emit it at all.
    "katmovie", "katmovie18", "katdrama", "katworld", "movieheist",
    "moviesbaba", "filmyflare", "gdirect", "gdrive", "g-drive", "google drive",
    # From the 270-post-per-site edge sweep, where each one named a file server
    # inside a scraped release label ("Ozark S01E01 NXStream", "480P [GDFlix]
    # 500MB"). Checked the same way as the group above: 0 rows of `posts` contain
    # the token in `clean_title` or `title`, so deleting it cannot eat a real
    # title. "Nexus" appeared in the same labels and was deliberately NOT added —
    # it is a word people title films with, and the residual scan will keep
    # reporting it for a human rather than let the edge silently blank a title.
    "gdflix", "modiplay", "nxstream", "screenscape",
})

# ── views: the only thing that may be serialised ─────────────────────────────
#
# Output keys are ours. `id`/`stream_id`/`art` are opaque handles into our own
# server; nothing here names a site, a hoster or an upstream page.

_IDENTITY = {"id"}
_TITLE = {
    "title", "clean_title", "display_title", "year", "content_type", "seasons",
    "imdb_rating", "imdb_id", "tmdb_id", "genres", "synopsis",
    "is_animated", "industry", "country", "language",
}
# Art keys are deliberately ABSENT from the v1 views below: the stored
# `poster_url` can be a scraped site's own image path, so nothing may pass it
# through. `viewer._art_pair` is the only thing that adds `poster_url` /
# `backdrop_urls` to a public response, and it adds our own handle (or a public
# CDN URL) instead. v2 shapes use `poster` / `backdrops` the same way.
_COUNTS = {"release_count", "source_count"}
# `release_id`/`work_id` are ours; they name a row, never an upstream.
_RELEASE = {
    "id", "post_id", "release_title", "season", "episode",
    "quality", "codec", "size", "languages",
}
# `kind`/`playability`/`tier` describe *our* classification of a link and are the
# axes the player ranks on; they say nothing about who hosts it. `stream_id` is
# the opaque handle the client keys on: our own row id (`link_id`, v2) is ours to
# publish, but no v1 response carries a raw ledger id any more. `tracks` is the
# subtitle-track list for the link (Gap A3): each entry is a subtitle file's
# language + URL, harvested server-side from the resolver verdict or the
# importer's staging notes — the player needs the URL to fetch the file, the
# same way it needs the stream handle to start the video. The URL key is
# `subtitle_url`, NOT `url`: `url` is a PROVENANCE key and the `public_edge`
# scrub drops every PROVENANCE key from a v2 response, so a track filed
# under `url` would arrive with no file to fetch (same convention as the
# link's `play_url`). Serving a raw subtitle CDN URL is the first upstream
# URL in a bundle — a handle-based subtitle route is the follow-up if the
# parent wants the tracks addressed by token instead.
_LINK = {
    "stream_id", "play_url", "link_id", "release_id", "work_id",
    "status", "state", "kind", "playability", "group", "tier",
    "playable", "downloadable", "resumable", "is_resumable", "is_temporary",
    "ephemeral", "expires_at", "protocol", "container", "content_type",
    "mime_type", "http_status", "file_size_bytes", "size_bytes",
    "rank_score", "quality_score", "latency_ms", "speed_mbps", "measured",
    "last_evidence_at", "dead", "tracks",
}
VIEWS: dict[str, frozenset[str]] = {
    # GET /api/v1/posts — one list row.
    "post_brief": frozenset(_IDENTITY | _TITLE | _COUNTS),
    # GET /api/v1/posts/{id} — the same row plus its releases.
    # `option_groups` is the quality switch the player and the download card
    # read: one winner per band, each holding a projected link. It is built from
    # `project()`ed links only, and `test_redact` re-checks the finished shape.
    # `cast_names` is detail-only: the list row never renders cast, so the
    # list select does not fetch it and the list response does not carry it.
    "post_detail": frozenset(_IDENTITY | _TITLE | {"releases", "option_groups", "cast_names"}),
    "release": frozenset(_RELEASE | {"sources", "links", "print_label",
                                     "band", "quality_label"}),
    "link": frozenset(_LINK),
    # The quality ladder's copy of a link: what a player or a download card needs
    # to start it, and none of the link's diagnostic furniture. `mime_type` is the
    # probe-measured Content-Type of the winner copy (Session 71: the detail
    # screen's honest source row reads Instant Stream vs Direct File off it);
    # it names a format, never a hoster, so it is safe to publish.
    # `verified_at` is the serve-time freshness stamp (Player Fix v2 §6.2.5):
    # the epoch second the served link was last verified playable. The app
    # treats a stamp older than the window as unverified and re-asks.
    "ladder_link": frozenset({
        "stream_id", "play_url", "kind", "playable", "status", "expires_at",
        "is_resumable", "is_temporary", "file_size_bytes", "label", "mime_type",
        "verified_at",
    }),
    # GET /api/v1/stats — scale, no per-site breakdown.
    #
    # `sources_by_state` is the honest half of the link count: `unchecked` in it is
    # the number of mirrors nobody has knocked on, which is what `active_sources`
    # used to hide by equaling the total. Values are counts, keyed by the projection's
    # closed state vocabulary — no site, service or URL can ride in on them.
    "stats": frozenset({
        "posts", "releases", "sources", "active_sources", "resumable_sources",
        "temporary_sources", "works", "prints", "links", "streamable",
        "downloadable", "sources_by_state",
    }),
    # GET /api/data — the dashboard's aggregate panel.
    "dashboard_stats": frozenset({
        "sitemap_cached", "posts_count", "industry_counts", "hollywood_count",
        "bollywood_count", "anime_count", "releases_count", "sources_count",
        "active_sources", "resumable_sources", "dead_sources",
        # Which counters this answer measured and how old the stamp is. No site
        # identity can hide in a boolean, an ISO timestamp, or a list of counter
        # names drawn from this same view.
        "stats_source", "stamped_at", "unavailable",
    }),
    # v2 catalogue shapes (catalog_api.py builds these by hand; scrub enforces).
    "browse_item": frozenset(_IDENTITY | {
        "title", "year", "work_type", "animated", "adult", "poster", "backdrops",
        "rating", "genres", "languages", "country", "industry", "seasons",
        "episodes", "prints", "quality_max", "best_quality_score", "available",
        "flags", "identity_suspect", "entitlement", "first_seen_at", "updated_at",
        # Derived season numbers (catalog_api._season_derivation): the regular
        # seasons present and the numbers in 1..span with no row — counts
        # only, no provenance.
        "season_numbers", "seasons_missing",
    }),
    "print": frozenset({
        "release_id", "print_id", "work_id", "print_label", "label", "coverage",
        "resolution", "quality_label", "source_tag", "codec", "bit_depth", "hdr",
        "container", "quality_score", "size_bytes", "counts", "links", "edition",
        "audio", "subtitle_mode", "details", "flags", "season_number",
        "part_number", "episode_range",
    }),
    # The account surface's own two shapes (`accounts_api.py`), published here
    # rather than hand-built at the edge: a payment the ledger recorded and the
    # entitlement that payment may one day buy.
    #
    # `account_payment` deliberately has NO `tid` key. A transaction id is a
    # payment artifact the submitter just read off their own SMS — echoing it
    # back would put it in a server access log and a client cache for no benefit,
    # and `payments.py` promises never to do that. What the receipt confirms is
    # the row's identity, price and state, which is everything the app needs to
    # show "pending verification".
    # `account_entitlement` is the three keys `docs/FULL_MASTER_FEATURE_INVENTORY.md`
    # §M-MON-01 names, and nothing else: no plan history, no amounts, no
    # operator note, no account id.
    "account_payment": frozenset({
        "payment_id", "status", "plan", "amount_pkr", "method", "submitted_at",
    }),
    "account_entitlement": frozenset({"vip", "vip_until", "pending", "vip_cancelled_at"}),
}


class ProjectionError(ValueError):
    """A view was asked for that this module does not publish."""


# The live needles, in two tiers, because detection and rewriting need different
# vocabularies:
#   _NEEDLES  — everything we can name (sites, hosters, mirrors, whatever the
#               ledger records). Used to *test* a payload: no public body may
#               contain any of these. Broad on purpose.
#   _TEXT_NEEDLES — sites and curated brands only. Used to *rewrite* a title.
#               Hoster ids stay out of it: they are strings like "example",
#               "standard", "direct", and a title cleaner that deletes English
#               words would eat the catalog, not just its provenance.
_NEEDLES: frozenset = frozenset(n for n in BASE_NEEDLES if len(n) >= 4)
_TEXT_NEEDLES: frozenset = _NEEDLES


def _rebuild_needle_indexes() -> None:
    """Derived per-needle work, built once per vocabulary — never per string.

    `_drop_needles` used to sort the needle list, lower-case the input once
    per needle, and recompile each needle's regex on every call: for the
    9,480-release One Piece pack post (2026-11-15) that was 4.27M
    ``.lower()`` calls and 17 s of a 22 s detail fetch. The derived
    structures below are the same data in usable form — longest-first
    order, one compiled pattern per needle, one alternation for the
    glued-compound check — and the ONLY writer is :func:`set_needles`,
    which rebuilds them (and clears the scrub cache) on every vocabulary
    change, so a test that swaps needles can never read a stale index.
    """
    global _NEEDLES_BY_LENGTH, _NEEDLE_PATTERNS, _GLUED_NEEDLES, _GLUED_RE
    global _NEEDLES_VERSION
    _NEEDLES_VERSION += 1
    _NEEDLES_BY_LENGTH = sorted(_TEXT_NEEDLES, key=len, reverse=True)
    _NEEDLE_PATTERNS = {
        needle: re.compile(
            rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", re.IGNORECASE)
        for needle in _NEEDLES_BY_LENGTH}
    _GLUED_NEEDLES = frozenset(n for n in _TEXT_NEEDLES if len(n) >= 5)
    _GLUED_RE = re.compile("|".join(
        sorted((re.escape(n) for n in _GLUED_NEEDLES), key=len, reverse=True))
        or "(?!)")  # empty alternation must match nothing, not everything


_NEEDLES_BY_LENGTH: list = []
_NEEDLES_VERSION = 0
_NEEDLE_PATTERNS: dict = {}
_GLUED_NEEDLES: frozenset = frozenset()
_GLUED_RE = re.compile("(?!)")
_rebuild_needle_indexes()

#: A token that cannot be ordinary English: it carries a hyphen, a dot or a digit
#: ("g-direct", "v-cloud", "7starhd", "rogmovies.one"). A plain-word hoster id
#: ("standard", "example", "nexus") stays out of the *rewriting* vocabulary,
#: because a cleaner that deletes English words would eat the catalog.
_BRAND_SHAPE_RE = re.compile(r"[-.0-9]")
#: …and a token that is *entirely* a size, a resolution or a codec is not a brand,
#: however digit-shaped it looks. "1080p" and "650mb" must survive the cleaner;
#: "1XPlayer" and "7starhd" are brands that merely start with a digit, and a
#: prefix test would have protected exactly the wrong tokens.
_SIZEISH_RE = re.compile(
    r"""(?:\d+(?:[pk]|fps|hz|bit|bps|gb|mb|kb|tb|,\d+|\.\d+)"""
    r"""|\d+[xX]\d+|[hx]\.?26[45]|hevc|avc|[48]k|uhd|esub)""",
    re.IGNORECASE | re.VERBOSE)


def brand_shaped(token: str) -> bool:
    return (len(token) >= 6 and sum(c.isalpha() for c in token) >= 4
            and _BRAND_SHAPE_RE.search(token) is not None
            and _SIZEISH_RE.fullmatch(token) is None)


def set_needles(needles, text_needles=None) -> None:
    global _NEEDLES, _TEXT_NEEDLES
    broad = frozenset(str(n).lower() for n in needles
                      if n and len(str(n)) >= 4 and str(n).lower() not in GENERIC_TOKENS)
    keep = text_needles if text_needles is not None else needles
    text = frozenset(str(n).lower() for n in keep
                     if n and len(str(n)) >= 4 and str(n).lower() not in GENERIC_TOKENS)
    # Anything brand-shaped is safe to delete from display text even when the
    # conservative list did not know it: a scraper that recorded `service =
    # "g-direct"` told us a brand, not a word.
    text |= frozenset(n for n in broad if brand_shaped(n))
    _NEEDLES, _TEXT_NEEDLES = broad, text
    # The vocabulary changed: rebuild the derived needle indexes and drop
    # every memoized scrub — a cached answer belongs to the old vocabulary.
    _rebuild_needle_indexes()
    _scrub_cached.cache_clear()


def needles() -> frozenset:
    return _NEEDLES


def text_needles() -> frozenset:
    return _TEXT_NEEDLES


#: A trailing ``" – Some.Site"`` suffix — the shape a scraped page headline
#: ends with, whether or not that domain is in the registry yet.
_TRAILING_SOURCE_RE = re.compile(
    r"""\s*(?:[-–—|·:;,]|\band\b)\s*
        [A-Za-z0-9_.\-]*
        \.(?:fit|top|xyz|com|net|org|icu|link|buzz|click|world|hair|rich|dentist|
            press|movie|movies|shop|pro|live|today|run|cloud|drive|site|online|
            space|store|cam|band|pub|watch|stream|page|wiki|feedback|play|rest|
            society|show|email|fm|rocks|network|services|works|fun|cyou|sbs|limo)
        \s*$""",
    re.IGNORECASE | re.VERBOSE,
)
#: Anywhere in the string, a hostname — whatever the registry has or has not
#: heard of. Shape-matched on purpose: the 6.1M URLs in this ledger end in 118
#: different TLDs ("com", "io", "beer", "dad", "ist", "boats", "sbs", "cfd"…),
#: so a whitelist of known suffixes would rot the week a mirror moves — and a
#: mirror moving is exactly the event this layer has to survive silently,
#: because that is when a site name reaches a public body.
#:
#: The TLDs that actually occur in this ledger's own 6.1M recorded URLs
#: (measured, not guessed — 118 distinct suffixes, including the exotic mirrors
#: our scrapers live on: "beer", "dad", "ist", "sx", "cfd", "boats", "sbs").
#: Shape alone is not enough to call something a hostname: this catalog is full
#: of honest dotted titles — "Ra.One", "B.Tech", "C.I.Ape", "A.I.SHA My Virtual
#: Girlfriend", "BA.BL", "Mr.Fang", "U.S.A.", "Train.Dreams", "Wedding.con" — and
#: every one of them is safe here because its final segment is not a suffix any
#: registrar sells. A brand-new TLD on a *known* brand still goes: the needle and
#: the orphan-TLD rules do not care what the suffix is.
_REAL_TLDS = frozenset({
    "com", "net", "org", "in", "io", "co", "xyz", "info", "biz", "me", "tv", "cc",
    "us", "uk", "eu", "ca", "au", "de", "jp", "cn", "ru", "br", "mx", "za", "nz",
    "sg", "my", "pk", "bd", "ng", "id", "tr", "pl", "nl", "it", "es", "se", "no",
    "to", "tk", "ml", "ga", "cf", "gq", "ai", "im", "je", "gg", "sh", "ac", "ad",
    "ly", "ma", "tn", "dz", "eg", "sa", "ae", "qa", "kw", "om", "ye", "jo", "lb",
    "sy", "iq", "ir", "af", "uz", "tm", "kg", "kz", "tj", "mn", "kr", "hk", "tw",
    "th", "vn", "la", "mm", "kh", "np", "bt", "mv", "mu", "mt", "mk", "md", "ua",
    "by", "ge", "am", "az", "is", "fo", "gi", "li", "lu", "ch", "at", "be", "dk",
    "fi", "is", "ie", "pt", "gr", "hu", "cz", "sk", "si", "hr", "ba", "rs", "al",
    "ro", "bg", "cy", "lv", "lt", "ee", "fi", "site", "online", "live", "fun",
    "cloud", "link", "store", "shop", "space", "world", "click", "buzz", "top",
    "pro", "icu", "cyou", "sbs", "xyz", "beer", "dad", "ist", "sx", "cfd", "mom",
    "beauty", "vip", "pw", "ws", "cm", "download", "club", "app", "today", "study",
    "baby", "one", "wtf", "wiki", "so", "tips", "zip", "wales", "tech", "cx",
    "fit", "name", "boats", "pics", "lat", "wf", "rest", "ag", "su", "mobi",
    "email", "asia", "ink", "tc", "pm", "lol", "re", "im", "fyi", "army", "stream",
    "art", "bar", "gl", "tel", "cash", "guru", "st", "bio", "you", "yt", "be",
    "scot", "moe", "website", "company", "google", "day", "free", "sarl", "fm",
    "talk", "bike", "monster", "watch", "ngo", "dating", "zone", "menu", "hair",
    "rich", "dentist", "press", "movie", "movies", "run", "drive", "band", "pub",
    "page", "feedback", "play", "society", "show", "rocks", "network", "services",
    "works", "limo", "media", "life", "house", "shop", "blog", "dev", "xyz",
})
_DOMAIN_TLD_ALT = "|".join(sorted((re.escape(t) for t in _REAL_TLDS),
                                  key=len, reverse=True))
#: A hostname anywhere in the string. The label before the suffix needs three
#: characters, which is what keeps "Ra.One" and "Mr.Fang" (two-letter labels)
#: and "B.Tech"/"C.I.Ape" (one-letter initials) intact; the tail lookahead
#: forbids a dot as much as a letter, which is what keeps a dotted *filename*
#: whole — "The.Shadow.Effect.2017..XviD.AC3" has no segment that both reads as
#: a TLD and ends the token, so nothing is cut out of its middle.
_DOMAIN_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9._-])(?:[A-Za-z0-9_-]{1,62}\.)*"
    r"[A-Za-z][A-Za-z0-9_-]{2,62}\.(?:" + _DOMAIN_TLD_ALT + r")"
    r"(?![A-Za-z0-9_.-])", re.IGNORECASE)

_EMPTY_GROUP_RE = re.compile(r"[\[\(\{]\s*[\]\}\)]")
#: What a whole-word deletion leaves behind when the brand was a domain: the
#: registry knows "Vegamovies" and the TLD that followed it was never a word, so
#: "x264 | .is" is what survives. No honest label starts a standalone token with
#: a dot, so the fragment goes.
_ORPHAN_TLD_RE = re.compile(r"(?:^|(?<=\s))\.[A-Za-z][A-Za-z0-9]{1,11}(?=[\s&|$]|$)")
#: A scraped release label that stops describing the print and starts naming the
#: machine serving it: "Prahaar Stream Server Cineverse", "… S01E01 Server 03",
#: "… = Direct Link". Roughly 117k ledger rows are written this way, and the marker
#: word is the scraper's own, so everything from it to the end is a server
#: introduction and goes. Not at position 0: "Server" is a legitimate title, and a
#: label that *begins* with the marker names no print either way.
#:
#: This exists because an unrecognised hoster ("IQSmart", "VidZee", "Peachify") is a
#: plain English-shaped word: widening the rewriting vocabulary to delete it by shape
#: would delete honest copy as well. Cutting at the marker deletes the sentence, not
#: the language.
_SERVER_TAIL_RE = re.compile(
    r"(?<=\S)\s+(?:stream\s+(?:server|movie|link)|server\s+\d+|direct\s+links?"
    r"|all\s+direct\s+links|server\b(?=\s*$))\b.*$",
    re.IGNORECASE)
#: …and when a label is *nothing but* that introduction ("Direct Links", "Google
#: Drive", "Online Stream 2"), there is no print in it to keep: say so by returning
#: nothing, which makes the caller fall back to our own `clean_title`.
_PURE_DESCRIPTOR_RE = re.compile(
    r"^(?:(?:google\s+)?(?:drive|gdrive|g[- ]?drive)|direct\s+links?|online\s+streams?"
    r"|server\s*\d*|stream(?:\s+server)?|links?|single\s+server\s+links?"
    r"|(?:watch|play)\s+online|all\s+direct\s+links?)$",
    re.IGNORECASE)
_ORPHAN_SEP_RE = re.compile(r"\s*(?:[-–—|·:,]\s*)+(?:[-–—|·:,]\s*)+")


def _decode_entities(text: str) -> str:
    """Resolve HTML character references before anything else looks at the string.

    A stored title is whatever the site's page said, and a page says an apostrophe
    as ``&#8217;`` and a dash as ``&ndash;``. Decoding is the difference between
    serving ``JoJo&#8217;s Bizarre Adventure`` and serving the title.

    Run twice on purpose: a CMS that escaped its own escapes answers
    ``&amp;#8217;``, which becomes a readable ``&#8217;`` on the first pass and only
    resolves on the second. Two passes is the bound — an input built as a long
    ``&amp;amp;amp;…`` chain would otherwise make this loop as many times as the
    caller's patience allows.

    ``&nbsp;`` decodes to U+00A0, a space nothing else here treats as one, so it is
    folded to an ordinary space in the same breath.
    """
    if "&" not in text:
        return text
    return html.unescape(html.unescape(text)).replace("\xa0", " ")

#: A deletion must not leave the reader staring at a hole. Once the brand is
#: gone, a connective that now points at nothing ("… links Free on",
#: "उपलब्ध सिर्फ़ पर") is the last visible trace of the sentence we removed — and a
#: naked eye that spots one starts looking for the rest. Only words that cannot
#: *end* a noun phrase are peeled: prepositions, articles, copulas, case
#: markers. Nouns and adjectives are never in this list, so "Rush Hour",
#: "Game Over", "Check In", "…: The Movie" and "Free" keep their last word.
_DANGLING_CONNECTIVES = frozenset({
    "on", "at", "by", "for", "of", "to", "and", "or", "but", "nor", "the", "a",
    "an", "is", "are", "was", "were", "be", "been", "with", "from", "than",
    "per", "via", "into", "onto", "towards", "upon",
    # Devanagari postpositions and case markers — the Hindi scrapers' blurbs are
    # the bulk of this catalog and they hang together the same way.
    "पर", "में", "से", "के", "की", "का", "को", "लिए", "सिर्फ़", "सर्फ", "और", "एक",
    "तक", "अपनी", "वाला", "वाली", "है", "हूँ",
})
#: …and the same word sitting just before a separator instead of at the end.
_DANGLING_BEFORE_SEP_RE = re.compile(
    r"\b(?:" + "|".join(sorted((re.escape(w) for w in _DANGLING_CONNECTIVES),
                               key=len, reverse=True)) + r")\s*(?=[|·])")
#: Punctuation standing alone after a space is the corpse of a deleted brand
#: ("… Free on ."); punctuation glued to a word belongs to that word ("Inc.",
#: "What?!", "(2024)"). Only the detached kind is peeled.
_DETACHED_TAIL_PUNCT_RE = re.compile(r"\s+[.,;:·\-–—|&]+\s*$")


def _peel_dangling(text: str) -> str:
    """Drop connectives that lost the thing they pointed at.

    Two positions matter: at the very end of the string, where a trailing
    connective is the corpse of the sentence the brand lived in, and immediately
    before a separator, which is where the scraped Hindi blurbs put their hole
    ("… उपलब्ध सिर्फ़ पर | Dual Audio").

    Punctuation a peel did not touch is kept — "Kidnapping Inc." and "C.I.D."
    need their final dot, and a cleaner that amputates it is damaging the copy
    rather than protecting anyone. Brackets are never peeled either: "(2024)"
    is a balanced part of a title."""
    out = text
    while True:
        core = out.rstrip()
        cut = _DETACHED_TAIL_PUNCT_RE.sub("", core)
        if cut != core:
            out = cut
            continue
        tokens = core.split()
        if not tokens:
            return ""
        # A one-word string is a title, not a fragment: "From", "Is", "Server"
        # are all real catalog titles, and 41 of them were being emptied before
        # this line existed. Only a connective that has a title behind it dangles.
        if len(tokens) == 1:
            return core
        if tokens[-1].lower() in _DANGLING_CONNECTIVES:
            out = core[:len(core) - len(tokens[-1])]
            continue
        peeled = re.sub(r"\s{2,}", " ", _DANGLING_BEFORE_SEP_RE.sub("", core))
        if peeled == core:
            return core
        out = peeled


def _drop_needles(text: str) -> str:
    """Delete known site/brand tokens from display text.

    Whole-word first, because the needle list contains mirror TLDs: a substring
    match on "bond" would eat "Bondi Banks". Then whole *word-chunks*: a scraped
    headline glues the brand to a label ("OfficialRogmovies", "HDHub4uIndia"),
    and a chunk like that is a brand compound, not a word a viewer needs. A chunk
    is only dropped when a brand is inside it and the chunk is short enough to be
    one name rather than a sentence.

    The loop lowers the input ONCE: every substitution only deletes text, so
    a needle absent from the original lower-casing can never appear later,
    and a needle an earlier substitution removed costs one wasted regex
    that finds nothing. The patterns and the glued alternation are the
    module-level indexes :func:`_rebuild_needle_indexes` maintains.
    """
    out = text
    lowered = out.lower()
    for needle in _NEEDLES_BY_LENGTH:
        if needle not in lowered:
            continue
        out = _NEEDLE_PATTERNS[needle].sub("", out)
    if _GLUED_NEEDLES:
        kept = []
        for word in out.split():
            core = word.strip("()[]{}<>\"',.;:!?|·-–—&").lower()
            if len(core) <= 40 and _GLUED_RE.search(core):
                continue
            kept.append(word)
        out = " ".join(kept)
    return re.sub(r"\s{2,}", " ", out)


def scrub_text(value) -> str:
    """Remove every *known* site/brand token from one display string.

    Deliberately not clever: it deletes whole-word tokens the needle list
    recognises, and trailing ``" – Some.Site"`` suffixes that end in a real
    registrable TLD. Guessing at an unknown brand from its shape would eat
    honest labels ("– Part 2", "{Hindi – Amazon Prime}"), so an unrecognised
    brand survives here and is reported by ``test_redact``'s residual scan
    instead — which is how the curated list grows. Anything the UI actually
    renders should come from :func:`public_label`, which is built from
    structured columns and cannot name a source at all.

    The ledger keeps the original text untouched: this is a rendering decision
    at the edge, never a rewrite of stored data.

    Results are memoized per input string (a 9,480-release pack post repeats
    the same long title thousands of times): the function is pure over its
    input plus the module-level vocabulary, and :func:`set_needles` clears
    the cache on every vocabulary change."""
    text = str(value if value is not None else "")
    if not text:
        return ""
    return _scrub_cached(text)


@functools.lru_cache(maxsize=4096)
def _scrub_cached(text: str) -> str:
    """The memoizable half of :func:`scrub_text`: pure over one string."""
    out = _decode_entities(text)
    # Checked before the cut as well as after it: "All Direct Links" would
    # otherwise leave the orphan word "All" standing where a label used to be.
    if len(out.split()) > 1 and _PURE_DESCRIPTOR_RE.match(out):
        return ""
    out = _SERVER_TAIL_RE.sub("", out)
    out = _DOMAIN_TOKEN_RE.sub(" ", out)
    out = _drop_needles(out)
    out = _TRAILING_SOURCE_RE.sub("", out)
    out = _ORPHAN_TLD_RE.sub("", out)
    out = _drop_needles(out)
    out = _EMPTY_GROUP_RE.sub("", out)
    out = _ORPHAN_SEP_RE.sub(" · ", out)
    out = re.sub(r"\s{2,}", " ", out)
    out = out.strip(" \t-–—|·:,>&")
    out = re.sub(r"^[:·\-–—\s]+", "", out)
    out = _peel_dangling(out)
    # A label that is only the server introduction is no label at all — but a
    # one-word title ("Server", "Direct") is a title, so only a multi-word
    # remainder is treated as a descriptor.
    if len(text.split()) > 1 and _PURE_DESCRIPTOR_RE.match(out):
        return ""
    # Empty is honest. Returning the original because cleaning left nothing would
    # put the brand we just deleted back on the screen; the caller has its own
    # `clean_title` to fall back on.
    return out.strip()


def public_label(release, title=None) -> str | None:
    """A provenance-free name for one print, built from structured columns.

    Netflix shows "HD · 5.1" rather than the file's headline; we have the same
    columns (`quality`, `codec`, `size`, `languages`, `season`, `episode`), so
    the user gets an honest label and the scraper's brand suffix never appears.
    """
    row = release if isinstance(release, dict) else dict(release)
    parts = []
    season = str(row.get("season") or "").strip()
    episode = str(row.get("episode") or "").strip()
    if season and episode:
        parts.append(f"{season.upper()} {episode.upper()}")
    elif season:
        parts.append(season.upper() if season.upper().startswith("S") else f"Season {season}")
    elif episode:
        parts.append(episode.upper())
    quality = str(row.get("quality") or "").strip()
    codec = str(row.get("codec") or "").strip()
    rung = " ".join(x for x in (quality, codec) if x)
    if rung:
        parts.append(rung)
    audio = str(row.get("languages") or "").strip()
    if audio:
        parts.append(audio)
    size = str(row.get("size") or "").strip()
    if size:
        parts.append(size)
    label = " · ".join(parts).strip(" ·")
    if not label:
        raw = row.get("release_title") or row.get("print_label")
        return scrub_text(raw) if raw else None
    return scrub_text(label)


#: Placeholder words our own scrapers store when a field was blank upstream.
#: They are not provenance, but they are not a genre either, and a card that
#: reads "Unknown" next to the title is worse than one that reads nothing.
_BLANK_TOKENS = frozenset({"unknown", "none", "null", "n/a", "other", "-"})

#: Display placeholders — values that mean "we do not know", never a real
#: language / country / industry / genre. Dev-cleanup (2026-11-18): the
#: ledger stores these literals on ~60–100k works per field (language
#: "Unknown" 62,654 posts; country 102,877; industry 103,608) because the
#: merge used to write the word "Unknown" when a source had no value.
#: This is the ONE shared set: the v2 read model (catalog_api), the v1
#: projection (project() below) and the write choke point
#: (fast_fetch._normalize_scraped_data) all read it from here, so the
#: rule cannot drift between paths. Matching is on the casefolded,
#: whitespace-collapsed token, so "Unknown", "UNKNOWN" and " unknown "
#: are all placeholders — and so is the computed label "Unknown print",
#: which the old print_label() minted for prints with no describable
#: parts.
PLACEHOLDER_VALUES = frozenset({
    "unknown", "unknown print", "n/a", "n.a.", "null", "none", "tbd",
    "undefined", "not specified", "not available", "not applicable",
})


def is_placeholder_value(value) -> bool:
    """True when `value` carries no real display value: None, blank, or
    one of the placeholder words above."""
    if value is None:
        return True
    text = " ".join(str(value).split()).casefold()
    return text == "" or text in PLACEHOLDER_VALUES


def clean_text_value(value):
    """A display string, or None when it is blank or a placeholder."""
    if value is None:
        return None
    text = str(value).strip()
    return None if is_placeholder_value(text) else text


def _list_items(value) -> list:
    """A stored list field as plain items: a JSON array, a bare list, or
    a delimiter-separated string (comma, semicolon, pipe, slash)."""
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


def clean_text_list(value) -> list:
    """A stored list field with placeholder tokens dropped."""
    return [item for item in _list_items(value)
            if not is_placeholder_value(item)]


#: Genre tokens that are not genres — platform names, release-status
#: words and dub markers the importers filed verbatim into `genres`
#: ("Hindi Dub" on 11,047 works, "NETFLIX" on 1,908, "COMPLETED" on
#: 745). Compared on the casefolded, whitespace-collapsed token, so
#: "NETFLIX", "Netflix" and " netflix " all match. "Animes" is not
#: dropped, it is normalised to "Anime" (see below). Stored rows are
#: untouched — this curates at serve time only, so a wrong entry here
#: hides a chip, never deletes data.
GENRE_DENYLIST = frozenset({
    # Platforms.
    "netflix", "amazon prime", "amazon prime video", "prime video",
    "disney+", "disney plus", "disney+ hotstar", "hotstar", "hbo",
    "hbo max", "max", "hulu", "apple tv", "apple tv+", "zee5",
    "sonyliv", "sony liv", "voot", "jio cinema", "jiocinema",
    "mx player", "alt balaji", "altbalaji", "ullu", "crunchyroll",
    "funimation", "aha", "eros now", "hoichoi", "mubi",
    "lionsgate play", "discovery+", "paramount+", "peacock", "amc+",
    "shudder", "kanopy", "sunnxt", "sun nxt", "shemaroo", "hungama",
    "yupp tv", "yupptv", "airtel xstream", "erosnow", "jiohotstar",
    # Release status, not a genre.
    "completed", "ongoing", "on-going", "on going", "coming soon",
    "announced", "cancelled", "canceled", "hiatus", "airing",
    "finished", "upcoming", "ended", "returning series", "tba",
    "to be announced", "not yet aired", "complete", "incomplete",
    # Dub / audio markers, not a genre (the language list carries this).
    "hindi dub", "hindi dubbed", "english dub", "english dubbed",
    "dual audio", "multi audio", "multi-audio", "dual-audio",
    "dubbed", "subbed", "multi audios", "dual audios", "hindi-dub",
    "english-dub", "multi language", "multilingual",
    "multi-language", "multiple audio", "all languages",
    "original audio", "original language",
})

#: Genre spellings normalised at serve time (the stored token stays).
GENRE_NORMALISATIONS = {"animes": "Anime"}


def curate_genres(value) -> list:
    """A work's genre list with non-genres dropped and spellings
    normalised. Placeholder tokens go first (a genre of "Unknown" is
    not a genre); then the denylist above; then tokens starting with
    "adapted from" ("Adapted From A Manga" is a source note, not a
    genre). Everything else passes through verbatim, original casing
    kept."""
    out = []
    for item in _list_items(value):
        token = " ".join(str(item).split()).casefold()
        if not token or token in PLACEHOLDER_VALUES:
            continue
        if token in GENRE_DENYLIST or token.startswith("adapted from"):
            continue
        out.append(GENRE_NORMALISATIONS.get(token, str(item).strip()))
    return out


def null_placeholders(value):
    """A value about to be filed, with its placeholders removed: a
    whole-value placeholder becomes None; a list loses placeholder
    items (None when nothing is left, the original shape kept — JSON
    stays JSON, a comma list stays a comma list); anything else passes
    through untouched. Junk genre tokens are NOT touched here: they are
    serve-time curation, never a write-time deletion (Zero Data Loss —
    only the absence of a value may be filed as NULL)."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        kept = [v for v in value if not is_placeholder_value(v)]
        return kept or None
    text = str(value).strip()
    if is_placeholder_value(text):
        return None
    if text.startswith("["):
        try:
            items = json.loads(text)
        except (ValueError, TypeError):
            items = None
        if isinstance(items, list):
            kept = [v for v in items if not is_placeholder_value(v)]
            return json.dumps(kept, ensure_ascii=False) if kept else None
    if "," in text or ";" in text:
        kept = [t.strip() for t in re.split(r"[,;]", text)
                if not is_placeholder_value(t.strip())]
        return ", ".join(kept) if kept else None
    return value
#: What a genre/`--`language list really contains. Some parsers mistook a page's
#: schema.org + WordPress block for the genre list, so these tokens — plus
#: anything with a digit, an underscore or a domain in it — are markup residue,
#: not a category, and a chip that says `wp-content` tells the user we are a
#: scraper rather than a product.
_JUNK_TOKENS = frozenset({
    "author", "authors", "avatar", "avatars", "uploads", "upload", "wp-content",
    "wp-json", "wp-includes", "name", "url", "image", "images", "item", "items",
    "position", "listitem", "list", "itemlist", "webpage", "website", "breadcrumb",
    "breadcrumbs", "graph", "@graph", "feed", "comment", "comments", "embed",
    "iframe", "src", "href", "id", "class", "style", "script", "div", "span",
    "page", "pages", "date", "time", "type", "kind", "site", "sites", "home",
})
#: A category label: letters and the punctuation genre names actually use
#: ("Sci-Fi", "Action & Adventure"). No digits, no dots — a dot is a domain, and
#: `image.tmdb.org` is not a genre however the scraper filed it. At most one hyphen:
#: "Sci-Fi" is a genre, "download-white-punjab-2023-480p" is a page slug.
_CATEGORY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 '&/()\-]*$")
#: `genre`/`language` chips are decoration; the first few carry the meaning.
MAX_LIST_TOKENS = 12
LIST_KEYS = frozenset({"genres", "language", "languages", "country", "industry"})
_MARKUP_RE = re.compile(r"[{}\"\\]|://|@type|<[^>]*>")


def _category_token(raw) -> str | None:
    """One list element, kept only if it could plausibly be a category name.

    The genre rules live here too, so the v1 projection cleans a list
    exactly the way the v2 read model's curate_genres() does: platform
    names, release-status words and dub markers are not genres, and
    "Animes" is the spelling "Anime". The denylist tokens are none of
    them a language, country or industry either, so dropping them from
    every list key is safe."""
    if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
        return None
    text = str(raw)
    if _MARKUP_RE.search(text):
        return None
    token = scrub_text(text).strip(" .,:;·-–—|&\"'()")
    # Diacritics fold for the shape check only ("Côte d'Ivoire" is a
    # country, not junk) — the original spelling is what is returned.
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", token)
                     if not unicodedata.combining(ch))
    if not (2 <= len(folded) <= 40) or not _CATEGORY_RE.match(folded):
        return None
    if folded.count("-") > 1:                      # a page slug, not a genre
        return None
    lowered = folded.lower()
    if (lowered in _BLANK_TOKENS or lowered in PLACEHOLDER_VALUES
            or lowered in _JUNK_TOKENS or lowered in GENRE_DENYLIST
            or lowered.startswith("adapted from")):
        return None
    return GENRE_NORMALISATIONS.get(lowered, token)


def public_list(value) -> str:
    """One stored list-field as the public may see it: real categories only.

    Cleans element by element and re-emits the same JSON shape the client already
    parses; the ledger keeps the raw string, so nothing is lost, only
    un-displayed. A comma/semicolon-separated stored value ("Hindi,
    Unknown") cleans token by token the same way and re-emits the same
    plain-string shape — a single token that cleans to nothing ("Unknown")
    becomes ""."""
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    try:
        items = json.loads(text)
    except (ValueError, TypeError):
        items = None
    if not isinstance(items, list):
        return ", ".join(_clean_tokens(
            [t.strip() for t in re.split(r"[,;]", text) if t.strip()]))
    return json.dumps(_clean_tokens(items), ensure_ascii=False)


# ── Rust meta-clean batch boundary (gradual replacement #4, live switch) ──
# Lazy + env-gated like tiers._rust_rank: flag off never imports
# meta_clean_fast (which imports this module), any load/Rust failure
# falls back to the Python implementations above — rollback is
# unsetting RADD_RUST_META_CLEAN and restarting. Parity proven
# 2026-12-12 (10k fuzz exact, 2.3-8x); Python stays authoritative.

_meta_fast = None
_meta_fast_tried = False


def _rust_meta():
    global _meta_fast, _meta_fast_tried
    if os.environ.get("RADD_RUST_META_CLEAN", "") != "1":
        return None
    if not _meta_fast_tried:
        _meta_fast_tried = True
        try:
            import meta_clean_fast

            if meta_clean_fast.rust_active():
                _meta_fast = meta_clean_fast
        except Exception:  # noqa: BLE001 — fallback is the design
            _meta_fast = None
    return _meta_fast


def _meta_batch(values, rust_name, py_call):
    values = list(values)
    fast = _rust_meta()
    if fast is not None and values:
        try:
            out = getattr(fast, rust_name)(values)
            if len(out) == len(values):
                return out
        except Exception:  # noqa: BLE001 — fall through to Python
            pass
    return [py_call(v) for v in values]


def public_list_batch(values) -> list:
    """[public_list(v) for v in values], exact, one batch crossing."""
    return _meta_batch(values, "public_list_batch", public_list)


def scrub_text_batch(values) -> list:
    """[scrub_text(v) for v in values], exact, one batch crossing."""
    return _meta_batch(values, "scrub_text_batch", scrub_text)


def clean_tokens_batch(values) -> list:
    """[_clean_tokens(v) for v in values], exact, one batch crossing."""
    return _meta_batch(values, "clean_tokens_batch",
                       lambda v: _clean_tokens(list(v)))


def curate_genres_batch(values) -> list:
    return _meta_batch(values, "curate_genres_batch", curate_genres)


def clean_text_list_batch(values) -> list:
    return _meta_batch(values, "clean_text_list_batch", clean_text_list)


def clean_text_value_batch(values) -> list:
    return _meta_batch(values, "clean_text_value_batch", clean_text_value)


def _project_post_derived(out: dict) -> None:
    """Derived display fields for a post row — the app renders these.

    ``display_title`` is the clean title (never a raw scraped filename);
    ``title`` / ``clean_title`` keep their stored values so existing clients
    and the identity machinery never change. ``imdb_rating`` is normalised
    to 0–10 (None when missing or unshowable, so the badge hides);
    ``industry`` / ``country`` / ``language`` lose their ``"Unknown"``
    placeholder (None, so the chip hides); ``synopsis`` loses
    ``/PLOT``-style section markers. The ledger is untouched — this is
    a serialisation decision at the edge.
    """
    display = title_clean.clean_display_title(
        out.get("title"), out.get("clean_title"))
    out["display_title"] = display or out.get("clean_title") or out.get("title") or ""
    out["imdb_rating"] = title_clean.normalize_rating(out.get("imdb_rating"))
    for key in ("industry", "country", "language"):
        value = out.get(key)
        if isinstance(value, str) and (
                is_placeholder_value(value) or value.strip() == "[]"):
            out[key] = None
    if "synopsis" in out:
        out["synopsis"] = title_clean.clean_synopsis(out.get("synopsis"))


def project(row, view: str) -> dict:
    """Allowlist one row/dict into `view`. Unknown keys are dropped silently:
    that is the point. A view name that is not published raises."""
    return project_many([row], view)[0]


def project_many(rows, view: str) -> list[dict]:
    """project() for a page of rows: list/text cleaning crosses the
    Rust batch boundary once per kind for the whole page (Python
    fallback when the flag is off or Rust is unavailable)."""
    allowed = VIEWS.get(view)
    if allowed is None:
        raise ProjectionError(f"unpublished view: {view!r}")
    srcs = [row if isinstance(row, dict) else dict(row) for row in rows]
    list_jobs = []   # (row_index, key, value)
    text_jobs = []
    outs = []
    for index, src in enumerate(srcs):
        out = {}
        for key, value in src.items():
            if key not in allowed:
                continue
            if key in LIST_KEYS and isinstance(value, str):
                list_jobs.append((index, key, value))
            elif key in TEXT_KEYS and isinstance(value, str):
                text_jobs.append((index, key, value))
            out[key] = value
        outs.append(out)
    for (index, key, _), cleaned in zip(
            list_jobs, public_list_batch([v for _, _, v in list_jobs])):
        outs[index][key] = cleaned
    for (index, key, _), cleaned in zip(
            text_jobs, scrub_text_batch([v for _, _, v in text_jobs])):
        outs[index][key] = cleaned
    for out in outs:
        if view in ("post_brief", "post_detail"):
            _project_post_derived(out)
        leaked = set(out) & PROVENANCE
        if leaked:
            # Unreachable while the allowlists are reviewed; loud if
            # someone edits one without reading this file.
            raise ProjectionError(
                f"view {view!r} publishes provenance: {sorted(leaked)}")
    return outs


def scrub(obj):
    """Recursively drop every PROVENANCE key from a hand-built tree (and clean
    every free-text value in it).

    Returns new containers, so the caller's own copy of the data — which may
    legitimately still hold provenance for internal use — is never mutated.
    Cleaning is collected across the whole tree and answered in one
    batch per kind (Rust when flagged, Python otherwise)."""
    jobs = []  # (out_dict, key, kind, value); kind: list|tokens|text

    def build(node):
        if isinstance(node, dict):
            out = {}
            for key, value in node.items():
                if key in PROVENANCE:
                    continue
                if key in LIST_KEYS:
                    kind = "tokens" if isinstance(value, (list, tuple)) else "list"
                    jobs.append((out, key, kind, value))
                    out[key] = None
                    continue
                if key in TEXT_KEYS and isinstance(value, str):
                    jobs.append((out, key, "text", value))
                    out[key] = None
                    continue
                out[key] = build(value)
            return out
        if isinstance(node, (list, tuple)):
            return [build(v) for v in node]
        return node

    result = build(obj)
    for kind, batch in (("list", public_list_batch),
                        ("tokens", clean_tokens_batch),
                        ("text", scrub_text_batch)):
        picked = [job for job in jobs if job[2] == kind]
        for (out, key, _, _), cleaned in zip(
                picked, batch([job[3] for job in picked])):
            out[key] = cleaned
    return result


def _clean_tokens(items) -> list[str]:
    """Already-parsed list (a v2 shape): real categories, first-seen casing,
    in order, capped — a card shows a handful of chips, not a keyword dump."""
    seen: dict[str, str] = {}
    for item in items:
        token = _category_token(item)
        if token:
            seen.setdefault(token.lower(), token)
    return list(seen.values())[:MAX_LIST_TOKENS]


def provenance_keys(obj, found=None) -> list[str]:
    """Every PROVENANCE key name anywhere in a tree — the structural half of the
    guarantee, independent of any allowlist."""
    seen = found if found is not None else []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in PROVENANCE:
                seen.append(str(key))
            provenance_keys(value, seen)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            provenance_keys(value, seen)
    return seen


#: Keys whose values are handles we minted (`mint_token`/`mint_text`): base64
#: noise, not information about anyone. A sentinel scan masks these before reading
#: text, because random noise collides with brand spellings.
MINTED_KEYS = frozenset({"stream_id", "art", "play_url", "download_url",
                         "link_ref", "work_ref", "backup_handles"})


def minted_values(obj, found=None) -> list[str]:
    """Every opaque handle in `obj`, so a scan can mask it before reading text.

    A `stream_id` is base64 noise, and noise collides: across a 560-post sample of
    the real catalog, the only way our own sentinel found a "site name" inside the
    quality ladder was a handle that happened to spell `gmpg` or `send`. Masking
    the handles keeps a real brand in a label visible while stopping the scan from
    crying wolf — and a handle is by construction not information about anyone.
    """
    seen = found if found is not None else []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in MINTED_KEYS:
                if isinstance(value, str) and len(value) >= 4:
                    seen.append(value)
                elif isinstance(value, (list, tuple)):
                    seen.extend(str(item) for item in value
                                if isinstance(item, str) and len(item) >= 4)
            else:
                minted_values(value, seen)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            minted_values(value, seen)
    return seen


def is_clean(obj, needles=None) -> list[str]:
    """Every provenance leak found in `obj`: forbidden key names, then known
    site/brand tokens anywhere in the serialised text. Empty list means clean.

    Opaque handles we minted are masked out first (see :func:`minted_values`);
    everything else is scanned as written."""
    bad = list(dict.fromkeys(provenance_keys(obj)))
    text = json.dumps(obj, ensure_ascii=False, default=str).lower()
    for value in dict.fromkeys(minted_values(obj)):
        text = text.replace(value.lower(), "<id>")
    for n in (needles if needles is not None else _NEEDLES):
        token = str(n).lower()
        if len(token) >= 4 and token in text:
            bad.append(token)
    return bad


def assert_clean(payload, needles=None) -> None:
    bad = is_clean(payload, needles)
    if bad:
        raise AssertionError(f"public payload contains provenance tokens: {sorted(bad)}")


# ── opaque handles ───────────────────────────────────────────────────────────
#
# A public response used to hand out `download_sources.id` next to
# `service`+`resource_id`, i.e. a stable primary key a third party could mirror
# as their own catalog id. `stream_id`/`art` replace it with a signed, opaque,
# reversible token: ours to mint, meaningless to everyone else, and tampering
# with one fails instead of resolving someone else's row.
#
# This is obfuscation, not authorisation — the route stays unauthenticated
# because the product is an unauthenticated catalog. It buys two real things:
# no stable upstream-shaped identifier in public, and no way to enumerate or
# forge ids without the secret.

_TOKEN_VERSION = 1

#: Version byte for the expiring handle :func:`mint_token` writes since the
#: security-fixes session: same XOR body, but the body carries the id *and*
#: the expiry instant, so a harvested handle dies on its own. Version 1
#: handles still parse (no expiry) for the deploy transition; nothing mints
#: them any more.
_TOKEN_VERSION_EX = 2

#: Default lifetime of a minted stream/download/art handle, in seconds.
#: The play/art/download flows press a handle within minutes; a day leaves
#: room for a slow browser while still bounding a leak.
TOKEN_TTL_SECONDS = 86400


def _keystream(secret: str, n: int, salt: str) -> bytes:
    out = b""
    counter = 0
    key = secret.encode("utf-8")
    while len(out) < n:
        out += hashlib.sha256(
            key + salt.encode("utf-8") + struct.pack(">I", counter)).digest()
        counter += 1
    return out[:n]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(token: str) -> bytes | None:
    if not isinstance(token, str) or not token:
        return None
    try:
        return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except Exception:
        return None


def mint_token(number: int, secret: str, ttl_seconds: int = 86400,
               now: float | None = None) -> str:
    """Sign one of our own integer row ids into an opaque public handle.

    Version 2 carries the expiry instant beside the id, so a harvested handle
    stops working ``ttl_seconds`` after it was minted (24 h by default — the
    play/art/download flows press a handle within minutes, and a day leaves
    room for a slow browser). Version 1 handles (no expiry) still parse, so
    handles minted just before a deploy keep working; nothing mints them any
    more. ``mint_text`` keeps no expiry on purpose: a ``work_ref`` is stored
    in favorites and progress rows and must resolve months later.
    """
    moment = time.time() if now is None else float(now)
    expires_at = int(moment + max(0, int(ttl_seconds)))
    raw = struct.pack(">qq", int(number), expires_at)
    body = bytes(a ^ b for a, b in zip(raw, _keystream(secret, len(raw), "id")))
    tag = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()[:4]
    return _b64(bytes([_TOKEN_VERSION_EX]) + body + tag)


def parse_token(token, secret: str, signed_only: bool = False,
                now: float | None = None) -> int | None:
    """Inverse of :func:`mint_token`; ``None`` for anything not minted by us.

    A plain integer is accepted unless ``signed_only``: the v1 field apps already
    key on row ids, so the route must keep serving them while the client moves to
    tokens. But a row id is *enumerable* — walking 1..3,070,247 would harvest
    every file URL we hold without our API ever naming a hoster — so the public
    port takes handles only, and the plain form survives on loopback for the
    operator's own curl and healing scripts."""
    if isinstance(token, int):
        return token if not signed_only else None
    text = str(token or "").strip()
    if not text:
        return None
    if text.isdigit():
        return None if signed_only else int(text)
    data = _unb64(text)
    if data is None or len(data) < 9:
        return None
    if data[0] == _TOKEN_VERSION_EX:
        # Expiring handle: version 2 + 16-byte body (id, expiry) + 4-byte tag.
        if len(data) != 1 + 16 + 4:
            return None
        body, tag = data[1:-4], data[-4:]
        want = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()[:4]
        if not hmac.compare_digest(tag, want):
            return None
        raw = bytes(a ^ b for a, b in zip(body, _keystream(secret, len(body), "id")))
        number, expires_at = struct.unpack(">qq", raw)
        moment = time.time() if now is None else float(now)
        return int(number) if expires_at > moment else None
    if data[0] != _TOKEN_VERSION or len(data) != 1 + 8 + 4:
        return None
    body, tag = data[1:-4], data[-4:]
    want = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()[:4]
    if not hmac.compare_digest(tag, want):
        return None
    raw = bytes(a ^ b for a, b in zip(body, _keystream(secret, len(body), "id")))
    return int(struct.unpack(">q", raw)[0])


_VIP_PASS_VERSION = 3


def mint_vip_pass(expires_at: float, secret: str) -> str:
    """Sign an expiry instant into a compact VIP pass handle.

    A pass is a capability, not an account: whoever holds it is treated as VIP
    until the signed instant. It carries no user id, price or payment detail, so
    a leaked pass reveals nothing — and because there is no revocation list, the
    only way to end one early is to rotate the signing secret.
    """
    body = struct.pack(">q", int(expires_at))
    tag = hmac.new(secret.encode("utf-8"), b"vip" + body,
                   hashlib.sha256).digest()[:8]
    return _b64(bytes([_VIP_PASS_VERSION]) + body + tag)


#: The request header that carries a signed VIP pass (Session 126). The embed
#: player (WebView) cannot put a pass in the URL without leaving it in browser
#: history, so it sends the same signed pass here instead — the same
#: verification, the same expiry, never a bare boolean. Both `viewer` and
#: `api_v2` read it through this name so the two mirrors cannot drift apart.
VIP_PASS_HEADER = "X-Radd-Vip-Pass"


def parse_vip_pass(token, secret: str, now: float | None = None) -> float | None:
    """The expiry a pass was minted for, or ``None`` for anything not ours,
    tampered with, or already lapsed. A capability check, never an account."""
    data = _unb64(str(token or ""))
    if data is None or len(data) != 1 + 8 + 8 or data[0] != _VIP_PASS_VERSION:
        return None
    body, tag = data[1:9], data[9:]
    want = hmac.new(secret.encode("utf-8"), b"vip" + body,
                    hashlib.sha256).digest()[:8]
    if not hmac.compare_digest(tag, want):
        return None
    expires_at = float(struct.unpack(">q", body)[0])
    moment = time.time() if now is None else float(now)
    return expires_at if expires_at > moment else None


#: A download credit is a different capability from a VIP pass, so it carries
#: its own version byte and tag domain: a VIP pass must never parse as a credit
#: and a credit must never parse as a pass, even though both are signed the
#: same way. The token carries only the credit row's id — the expiry, the
#: handle it was bought for and whether it was used live in that row, so a
#: leaked token is one download of one movie, and only until it is spent.
_DOWNLOAD_CREDIT_VERSION = 4


def mint_download_credit(credit_id: int, secret: str) -> str:
    """Sign a download-credit row id into a one-time browser token."""
    body = struct.pack(">q", int(credit_id))
    tag = hmac.new(secret.encode("utf-8"), b"dlc" + body,
                   hashlib.sha256).digest()[:8]
    return _b64(bytes([_DOWNLOAD_CREDIT_VERSION]) + body + tag)


def parse_download_credit(token, secret: str) -> int | None:
    """The credit row id a token was minted for, or ``None`` for anything not
    ours or tampered with. Expiry and use are the row's job, not the token's."""
    data = _unb64(str(token or ""))
    if data is None or len(data) != 1 + 8 + 8 or data[0] != _DOWNLOAD_CREDIT_VERSION:
        return None
    body, tag = data[1:9], data[9:]
    want = hmac.new(secret.encode("utf-8"), b"dlc" + body,
                    hashlib.sha256).digest()[:8]
    if not hmac.compare_digest(tag, want):
        return None
    return int(struct.unpack(">q", body)[0])


#: Version byte for the live-TV channel handle :func:`mint_live_tv_handle`
#: writes: the body carries the registry channel id *and* the expiry
#: instant, so a harvested handle dies on its own after ``ttl_seconds``
#: (24 h by default, same as a movie handle). The tag domain ``b"tv"``
#: keeps a TV handle from ever parsing as a download credit (or vice
#: versa) even though both bodies are plain packed integers.
_LIVE_TV_HANDLE_VERSION = 5


def mint_live_tv_handle(channel_id: int, secret: str,
                        ttl_seconds: int = 86400,
                        now: float | None = None) -> str:
    """Sign a live-TV registry channel id into an opaque public handle.

    The app plays a channel by pressing ``/api/v1/stream?id=<handle>``,
    exactly like a movie — it never sees the upstream HLS URL. The handle
    expires, so a leaked channel URL outlives nothing.
    """
    moment = time.time() if now is None else float(now)
    expires_at = int(moment + max(0, int(ttl_seconds)))
    body = struct.pack(">qq", int(channel_id), expires_at)
    tag = hmac.new(secret.encode("utf-8"), b"tv" + body,
                   hashlib.sha256).digest()[:8]
    return _b64(bytes([_LIVE_TV_HANDLE_VERSION]) + body + tag)


def parse_live_tv_handle(token, secret: str,
                         now: float | None = None) -> int | None:
    """The registry channel id a TV handle was minted for, or ``None``.

    ``None`` for anything not minted by us, tampered with, or expired —
    including movie stream handles, download credits and VIP passes, which
    all carry a different version byte.
    """
    data = _unb64(str(token or ""))
    if (data is None or len(data) != 1 + 16 + 8
            or data[0] != _LIVE_TV_HANDLE_VERSION):
        return None
    body, tag = data[1:17], data[17:]
    want = hmac.new(secret.encode("utf-8"), b"tv" + body,
                    hashlib.sha256).digest()[:8]
    if not hmac.compare_digest(tag, want):
        return None
    channel_id, expires_at = struct.unpack(">qq", body)
    moment = time.time() if now is None else float(now)
    if expires_at < int(moment):
        return None
    return int(channel_id)


def mint_text(value: str, secret: str) -> str:
    """Opaque, reversible handle for a string (an art URL that has no row id)."""
    raw = value.encode("utf-8")
    body = bytes(a ^ b for a, b in zip(raw, _keystream(secret, len(raw), "txt")))
    tag = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()[:4]
    return _b64(bytes([_TOKEN_VERSION + 128]) + struct.pack(">H", len(raw)) + body + tag)


def parse_text(token, secret: str) -> str | None:
    data = _unb64(str(token or ""))
    if data is None or len(data) < 4 or data[0] != _TOKEN_VERSION + 128:
        return None
    size = struct.unpack(">H", data[1:3])[0]
    body, tag = data[3:-4], data[-4:]
    if len(body) != size:
        return None
    if not hmac.compare_digest(tag, hmac.new(secret.encode("utf-8"), body,
                                             hashlib.sha256).digest()[:4]):
        return None
    raw = bytes(a ^ b for a, b in zip(body, _keystream(secret, len(body), "txt")))
    return raw.decode("utf-8", "replace")


def _secret_file_path(db_path=None, secret_file=None):
    """Where the signing secret lives on disk, outside the catalog.

    An explicit path wins, then ``RADD_STREAM_SECRET_FILE``, then the file
    beside the catalog database (``stream_secret.key`` in the same directory).
    ``None`` when no location can be derived — the caller must then fail
    closed rather than invent one."""
    if secret_file:
        return Path(secret_file)
    env_file = os.environ.get("RADD_STREAM_SECRET_FILE")
    if env_file:
        return Path(env_file)
    if db_path is None:
        return None
    return Path(db_path).with_name("stream_secret.key")


def _read_secret_file(path):
    """The secret a file holds, or ``None`` when there is none to read.

    A missing file, an unreadable file and a blank file are all "no secret",
    never an error: the caller decides whether to generate one."""
    try:
        text = Path(path).read_text().strip()
    except Exception:
        return None
    return text or None


def _write_secret_file(path, secret: str) -> None:
    """Store a secret where only the operator's user can read it.

    Created with mode 0600 from the first byte: a secret written through a
    default-umask file would be readable by every local user until something
    remembered to chmod it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, secret.encode("ascii"))
    finally:
        os.close(fd)


def _read_legacy_db_secret(db_path):
    """The secret an older install persisted in the catalog's ``server_state``.

    Read-only by construction (``mode=ro``): this never creates the database
    or the table, so a fresh install with no legacy row simply has none. The
    value is migrated out to the secret file on first read — the database
    copy is a leak surface (anyone holding a catalog backup could forge every
    handle), so the file is the home from the first call on.
    """
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        # Session 125: serve-path pragmas (read-only handle — the helper
        # guards journal_mode).
        db_pragmas.apply_serve_pragmas(conn)
    except Exception:
        return None
    try:
        row = conn.execute(
            "SELECT value FROM server_state WHERE key = 'stream_secret'"
        ).fetchone()
    except Exception:
        return None
    finally:
        conn.close()
    return row[0] if row else None


def stream_secret(db_path=None, secret_file=None) -> str:
    """Per-install signing secret, persisted beside the catalog. Fails closed.

    Precedence, in order: ``RADD_STREAM_SECRET`` (deployment owns it);
    the secret file (``secret_file``, else ``RADD_STREAM_SECRET_FILE``,
    else ``stream_secret.key`` beside the catalog database); a legacy
    ``server_state`` row in the catalog, read once and migrated to the file;
    a freshly generated secret, written to the file with mode 0600. Never
    in the checkout, never in the git history, and — since the security
    fixes — never written into the catalog database: a catalog backup must
    not carry the key that forges every handle it holds.

    Audit critical 4 retired the constant fallback: a hardcoded secret is a
    public credential, so anyone holding the source could mint valid stream,
    download, and art handles against an unconfigured install. If no secret
    can be read or durably generated (no environment value and no writable
    location), this raises instead of returning any fallback. Callers must
    treat that as "refuse to sign", never as "use a default". The secret
    value is never included in the error text."""
    env = os.environ.get("RADD_STREAM_SECRET")
    if env:
        return env
    path = _secret_file_path(db_path, secret_file)
    if path is not None:
        stored = _read_secret_file(path)
        if stored:
            return stored
    if db_path is not None:
        legacy = _read_legacy_db_secret(db_path)
        if legacy:
            if path is not None:
                try:
                    _write_secret_file(path, legacy)
                except Exception:
                    pass  # the file is the home, not a gate: keep serving
            return legacy
    if path is None:
        raise RuntimeError(
            "no signing secret available: RADD_STREAM_SECRET is unset and no "
            "catalog path was given to persist a generated one; refusing to "
            "sign with a fallback")
    secret = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    try:
        _write_secret_file(path, secret)
    except Exception as exc:
        raise RuntimeError(
            f"cannot read or durably generate the signing secret for {path}; "
            "refusing to sign with a fallback") from exc
    return secret


# ── art: keep the image host ours ────────────────────────────────────────────

#: Both tables that can hold artwork, keyed by the `t=` query parameter a client
#: may pass. Nothing else is resolvable, so the redirector cannot be aimed at an
#: arbitrary table.
ART_TABLES = {"posts": "posts", "works": "cat_works"}


def art_ref(target_id, secret: str, base_url: str, kind: str = "poster",
            index: int = 0, table: str = "posts") -> str:
    """Public URL for a work's artwork: our host plus an opaque handle.

    Art is served by 302 like the stream route — no bytes cross this VM, no
    upstream host appears in the interface."""
    scope = "" if table == "posts" else f"&t={table}"
    return (f"{base_url.rstrip('/')}/api/v1/art?id={mint_token(target_id, secret)}"
            f"&k={kind}&n={index}{scope}")


def public_image_value(url) -> str | None:
    """The URL itself when its host is a third-party art CDN we may name.

    This is the only shape a season poster or an episode still may leave this box
    in: those rows are never routed through ``/api/v1/art`` (that redirector
    resolves a *work's* poster), so a non-public image URL is dropped rather than
    handed out. The scan is the same one :func:`public_art_value` uses.

    A neutral upload bucket is a special case: the host is a public provider and
    names nothing about us, but the filename was written by the uploader, so the
    whole URL has to clear the token scan before it goes out direct."""
    text = str(url or "").strip()
    if not text:
        return None
    authority = text.split("//", 1)[-1].split("/", 1)[0]
    if "@" in authority:
        # userinfo before the host can masquerade an allowed CDN while naming an
        # upstream in the bytes we hand out (`https://scraper.tld@image.tmdb.org/…`);
        # no ledger art is stored that way, so it is refused, not rewritten.
        return None
    host = authority.lower().split(":", 1)[0]
    if host in PUBLIC_IMAGE_HOSTS:
        return text
    if host in NEUTRAL_UPLOAD_HOSTS or host.endswith(NEUTRAL_UPLOAD_DOMAINS):
        return None if _url_names_source(text) else text
    return None


def public_art_value(url, post_id, secret: str, base_url: str,
                     kind: str = "poster", index: int = 0, table: str = "posts"):
    """Rewrite one stored image URL for public consumption.

    Art already on a public CDN is handed out directly (it names nothing about
    us or our sources); art hosted by a site we scrape becomes an ``art_ref``.
    With no base URL known (an offline test, a request without a Host header)
    the handle is root-relative, which every same-origin consumer resolves."""
    direct = public_image_value(url)
    if direct is not None:
        return direct
    text = str(url or "").strip()
    if not text:
        return None
    scope = "" if table == "posts" else f"&t={table}"
    if not base_url:
        return (f"/api/v1/art?id={mint_token(post_id, secret)}"
                f"&k={kind}&n={index}{scope}")
    return art_ref(post_id, secret, base_url, kind=kind, index=index, table=table)


def art_url_for(post_id: int, kind: str, index: int, db_path,
                table: str = "posts") -> str | None:
    """Resolve our own artwork handle back to the stored image URL.

    Internal by design: only the redirector calls it, only on the machine that
    holds the ledger."""
    from_table = ART_TABLES.get(str(table or "posts"), "posts")
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        try:
            # Session 125: serve-path pragmas.
            db_pragmas.apply_serve_pragmas(conn)
            row = conn.execute(f"SELECT poster_url, backdrop_urls FROM {from_table} "
                               "WHERE id = ?", (post_id,)).fetchone()
        except sqlite3.Error:
            return None
    if row is None:
        return None
    if kind == "poster":
        return row["poster_url"] or None
    if kind == "backdrop":
        raw = row["backdrop_urls"]
        try:
            items = json.loads(raw) if raw else []
        except Exception:
            items = [u for u in re.split(r"[,\s]+", str(raw or "")) if u.startswith("http")]
        if isinstance(items, list) and 0 <= index < len(items):
            return items[index] or None
    return None


def safe_location_url(url):
    """Percent-encode a redirect target so `send_header` can send it.

    `BaseHTTPRequestHandler.send_header` encodes header values as latin-1,
    so a `Location` carrying a raw non-ASCII character raises
    `UnicodeEncodeError` and the request dies with no HTTP response at all —
    live 2026-11-30: 15 of 23 tracebacks in the API log were exactly this,
    in `_serve_art` (`viewer.py`, `send_header("Location", target)`), and
    215,502 `posts` rows carry a non-ASCII poster or backdrop URL (an en
    dash in a scraped image slug, e.g. rareanimes). The fix is at the
    redirect, not the data: the stored URL is somebody else's address, and
    percent-encoding it is what the wire wants — the upstream host receives
    the same bytes.

    Already-encoded sequences survive (`%` is safe), ASCII URLs pass
    through unchanged, and a value that cannot be split into a URL answers
    None so the caller can refuse instead of crashing.
    """
    if not url:
        return None
    text = str(url)
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if not parts.scheme and not parts.path:
        return None
    netloc = parts.netloc
    if netloc:
        try:
            netloc.encode("ascii")
        except UnicodeEncodeError:
            try:
                if "@" in netloc:
                    userinfo, hostport = netloc.rsplit("@", 1)
                    prefix = userinfo + "@"
                else:
                    hostport, prefix = netloc, ""
                if ":" in hostport and not hostport.endswith("]"):
                    host, port = hostport.rsplit(":", 1)
                    suffix = ":" + port
                else:
                    host, suffix = hostport, ""
                netloc = prefix + host.encode("idna").decode("ascii") + suffix
            except (UnicodeError, ValueError):
                return None
    try:
        location = urllib.parse.urlunsplit((
            parts.scheme,
            netloc,
            urllib.parse.quote(parts.path, safe="/%"),
            urllib.parse.quote(parts.query, safe="=&%+;:@/?"),
            urllib.parse.quote(parts.fragment, safe="/%"),
        ))
        location.encode("latin-1")
    except (UnicodeEncodeError, ValueError):
        return None
    return location


def art_is_adult(target_id: int, db_path, table: str = "posts") -> bool:
    """Adult rule for the artwork redirector, in whichever table the art lives.

    A database that cannot be opened at all answers True too, so no failure
    mode of the lookup can show the art.
    """
    from_table = ART_TABLES.get(str(table or "posts"), "posts")
    try:
        conn = sqlite3.connect(db_path)
    except sqlite3.Error:
        return True          # unopenable database: refuse, never show
    with conn:
        try:
            # Session 125: serve-path pragmas.
            db_pragmas.apply_serve_pragmas(conn)
            row = conn.execute(f"SELECT is_18_plus FROM {from_table} WHERE id = ?",
                               (target_id,)).fetchone()
        except sqlite3.Error:
            return True          # unknown table or vanished row: show nothing
    return bool(row and row[0])


def adult_clause(alias: str = "posts") -> str:
    """The one adult rule, shared by every public emitter (same predicate the
    v2 read layer and the ledger views already use)."""
    return f"({alias}.is_18_plus IS NULL OR {alias}.is_18_plus = 0)"


def adult_work_clause(alias: str = "w") -> str:
    """The public-visibility predicate for WORKS: `adult_clause` plus the
    G1.1 denylist leg.

    A work is publicly visible only if it is unflagged AND not denylisted:
    `adult_denylist` holds public works (`is_18_plus = 0`) that contain >= 1
    flagged folded post (see `catalog_v2.DDL` and `adult_denylist.py`). The
    denylist is a small static table maintained by a refresh script — a
    lookup against it is NOT a request-time ledger read, which §3.1 forbids.
    INTERIM per Claude flag 5b: the final design is a precomputed column on
    `cat_works` (e.g. `has_flagged_source`) maintained by the merge/projector
    path when classifications change; until that path exists (gates G3/G5),
    this table is the maintenance mechanism.

    Work-level ONLY. Do NOT use this for posts: post ids != work ids, so the
    denylist leg would wrongly hide posts whose post id happens to equal a
    denylisted work id — and it would change the projector, which must KEEP
    denylisted works, flagged. Post paths use `adult_post_clause` (G1.2),
    which reaches the same two legs through the projection's work→post map.
    """
    return (f"({adult_clause(alias)} AND {alias}.id NOT IN "
            f"(SELECT work_id FROM adult_denylist))")


#: The three tables the post fold leg reads. All three are projection /
#: maintenance tables, never ledger release/source rows — so the leg is not
#: a request-time ledger read, which §3.1 forbids. `cat_work_sites` is the
#: projector's own work→post map; `cat_works.is_18_plus` is the precomputed
#: work flag; `adult_denylist` is the G1.1 maintenance table.
_POST_FOLD_TABLES = ("cat_work_sites", "cat_works", "adult_denylist")


def _has_projection(conn) -> bool:
    """True when the projection tables the post fold leg reads all exist.

    The serving database always has them; a bare ledger database (tests,
    a staging import) does not. The fold leg is skipped there — the post's
    own flag is then the only signal, exactly the pre-G1.2 behaviour —
    rather than failing the whole query on a missing table.
    """
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master"
            " WHERE type IN ('table', 'view') AND name IN (?, ?, ?)",
            _POST_FOLD_TABLES).fetchall()
    except sqlite3.Error:
        return False
    return {r[0] for r in rows} == set(_POST_FOLD_TABLES)


def adult_post_clause(alias: str = "p") -> str:
    """The public-visibility predicate for POSTS (G1.2): the post's own flag
    plus the fold leg.

    A post is publicly visible only if it is unflagged AND no work it is
    folded into is non-public — a flagged work (`cat_works.is_18_plus = 1`,
    whose flag comes from a flagged folded post: a flagged ledger
    release/source) or a denylisted work (`adult_denylist`). This is the
    G1.2 coverage of the cross-key residual: the 2,407 public posts folded
    into flagged works stay exposed on `/api/v1/posts` under `adult_clause`
    alone, because the denylist is work-level and a post-level flag cannot
    see it. The fold leg reaches the work through `cat_work_sites`
    (indexed on `post_id`), so it is an index-backed anti-join per row,
    not a scan — and it reads only projection/maintenance tables, never
    ledger release/source rows at request time.

    A post folded into BOTH a public and a non-public work is hidden:
    most-restrictive-wins, the plan's rule for identity (§3.1). A post
    with no work mapping at all is served on its own flag — there is no
    work to fold it into, and the v1 list is the only surface that serves
    unprojected posts.

    The adult-only domain leg is VACUOUS today (no `is_adult_only` flag
    exists anywhere yet — Phase 2 §2.1), so it contributes no rows; see
    the G1.2 coverage report. Do not add a domain clause here until the
    registry carries the flag.
    """
    return (
        f"({adult_clause(alias)} AND NOT EXISTS ("
        f"SELECT 1 FROM cat_work_sites s"
        f" JOIN cat_works w ON w.id = s.work_id"
        f" WHERE s.post_id = {alias}.id"
        f" AND (COALESCE(w.is_18_plus, 0) = 1"
        f" OR w.id IN (SELECT work_id FROM adult_denylist))))"
    )


def post_visibility_clause(conn, alias: str = "p") -> str:
    """The v1 post predicate for this database: the fold leg when the
    projection exists, the post's own flag alone when it does not.

    Every public post-reading path calls this instead of `adult_clause`
    directly, so the list, the detail-by-id, the search helpers, the
    rails and the counts cannot drift apart. `conn` is the caller's open
    connection; the check is three `sqlite_master` probes, no table read.

    Serve gate (2026-12-11): while `feature_serve_gate` is on, the
    proven-only post leg rides along, so v1 search/browse/rails/counts
    hide unproven titles exactly as v2 does. Flag off (default) the leg
    is `1 = 1` and this predicate is byte-for-byte the adult rule.
    """
    gate = serve_gate.post_clause(conn, alias) if conn is not None else "1 = 1"
    if conn is not None and _has_projection(conn):
        base = adult_post_clause(alias)
    else:
        base = adult_clause(alias)
    # Gate off: byte-for-byte the adult rule, no decorative AND 1 = 1.
    return base if gate == "1 = 1" else f"({base} AND {gate})"


def link_is_adult(source_id: int, db_path) -> bool:
    """Adult rule for the stream redirector, walking link → release → post.

    Every list route hides a flagged title, but a redirector addressed by a bare
    link id never sees the list: without this, the play route alone would be an
    adult viewer. An unknown link answers True too, so a vanished row, a typo and
    a flagged title are indistinguishable — and none of them plays. A database
    that cannot be opened at all answers True too, so no failure mode of the
    lookup can play.
    """
    try:
        conn = sqlite3.connect(db_path)
    except sqlite3.Error:
        return True          # unopenable database: refuse, never play
    with conn:
        try:
            # Session 125: serve-path pragmas.
            db_pragmas.apply_serve_pragmas(conn)
            row = conn.execute(
                """
                SELECT p.is_18_plus FROM download_sources s
                JOIN releases r ON r.id = s.release_id
                JOIN posts p ON p.id = r.post_id
                WHERE s.id = ?
                """, (source_id,)).fetchone()
        except sqlite3.Error:
            return True
    # No row means one of two things, and both refuse: an id that was never minted
    # (a typo, a stale bookmark) and a `download_sources` row whose release or post
    # has gone, which nothing lists any more. Both callers — `/api/v1/stream` and
    # `/api/v1/download` — address the same `download_sources` id space that
    # `fast_fetch.resolve_live_source` selects from, so this cannot refuse a link any
    # listing ever handed out.
    if row is None or row[0]:
        return True
    return False


# ── rate limiting: the documented buckets, in-app ────────────────────────────
#
# API_V2.md §16.5 specifies the header triple and the per-bucket budgets; the
# plan was "proxy first, in-app second", and the VM has no proxy in front of
# every route, so the numbers land here. Token bucket per client IP, in-memory:
# a restart is a reset, which is the right failure mode for a catalog that is
# public anyway.

BUCKET_LIMITS = {
    "play": (30, 60.0),      # /stream, /download, /m3u — the expensive ones
    # Art (`/api/v1/art`) has no warm form — there is no `redirect=0`
    # descriptor for a poster — but it is a background load, not a Play:
    # a grid paints dozens of posters a minute, and sharing play's 30/min
    # meant a poster burst 429'd the next real Play (Robo 501 re-test,
    # 2026-11-14: 4x 429 on art beside 9x 429 on stream in the same
    # window, 36 stream presses in the worst minute). Its own 120/min
    # bucket — 4x play, the same headroom as warm — bounds it without
    # starving play. See viewer._bucket_for for the routing.
    "art": (120, 60.0),     # /api/v1/art — poster redirects, never a Play
    # Warm presses (`redirect=0`) pay here, never into `play`. A warm press
    # resolves and describes a link without redirecting to the file, so it is
    # a background check — pre-resolve, preview, failover metadata — and a
    # fast scroll used to spend the play budget before Play was ever tapped
    # (Robo 501, 2026-11-14: 132 stream presses in 5 min, 50 in the worst
    # minute, then the 429 wall on links that were alive). 120/min is 4x the
    # play budget: it absorbs a crawl with headroom while still bounding
    # resolver work per IP, because a warm press does live resolution on
    # this one-vCPU box and unbounded would be a CPU buy. See
    # viewer._warm_press for which presses count as warm.
    "warm": (120, 60.0),    # redirect=0 descriptor presses on stream/download/resolve
    # Verified 2026-11-12 (baseline): browse is 60/min, NOT 10/min —
    # the 10 only ever applied to /stats. 60 stays: a CGNAT IPv4
    # carries ~75 users, but no starvation has been measured, and the
    # token bucket already absorbs bursts. If CGNAT starvation is ever
    # observed, doubling this bucket is the first step — not a blind
    # raise on a stale "10/min" reading.
    "browse": (60, 60.0),    # /posts, /works, /api/data, search, sitemap
    "reports": (10, 60.0),   # /stats
    "account": (30, 60.0),   # /api/v2/account* — cheap calls, but they carry a key
    # Sign-in attempts, and the number is a cost argument rather than a guess.
    # Every other bucket throttles something whose failure is an inconvenience;
    # this one throttles the route whose failure is someone else getting in. A
    # password check here runs a memory-hard KDF (`admin_panel.verify_password`) —
    # measured twice on this single-vCPU box at `nice -n 19`, and the spread is the
    # load: 419 ms per derive at load1 4.27, 1,013 ms at load1 ~9. So the ten
    # permitted attempts a minute are four to ten seconds of CPU nobody may buy, and
    # an unbounded login route is an outage with a form on it.
    # The per-username lockout in `admin_panel` caps how *close* any one name can be
    # guessed; this caps how much anybody may spend trying.
    "auth": (10, 60.0),      # /admin/login, /operator/login
}

#: The budget for a bucket name nobody declared. An unmapped route must still be
#: throttled (§16.5), so it pays into these numbers rather than into none.
DEFAULT_BUCKET = (60, 60.0)


class RateLimiter:
    def __init__(self, limits=None):
        self.limits = dict(BUCKET_LIMITS)
        if limits:
            self.limits.update(limits)
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}

    def check(self, bucket: str, client: str, moment: float | None = None) -> dict:
        """Consume one unit. Returns the IETF RateLimit-* triple plus `allowed`."""
        now = time.time() if moment is None else moment
        left, opened, limit, window = self.state(bucket, client, now)
        if left < 1:
            reset = max(0.0, window - (now - opened))
            return {"allowed": False, "limit": limit, "remaining": 0,
                    "reset": int(round(reset)), "retry_after": int(round(reset)) or 1}
        self._buckets[(bucket, client or "?")] = (left - 1.0, opened)
        if len(self._buckets) > 4096:      # a page of dead visitors must not grow RAM
            self._buckets = {k: v for k, v in self._buckets.items() if now - v[1] < window}
        reset = int(round(window - (now - opened)))
        return {"allowed": True, "limit": limit, "remaining": int(left - 1),
                "reset": max(0, reset)}

    def state(self, bucket: str, client: str, moment: float | None = None) -> tuple:
        """The bucket's live ``(left, opened, limit, window)`` without spending it.

        Refilling a window that has aged out is the same pure read `check()` does
        first, so a peek is never staler than the answer it mirrors."""
        limit, window = self.limits.get(bucket, DEFAULT_BUCKET)
        now = time.time() if moment is None else moment
        left, opened = self._buckets.get((bucket, client or "?"), (float(limit), now))
        if now - opened >= window:
            return float(limit), now, limit, window
        return left, opened, limit, window

    def peek(self, bucket: str, client: str, moment: float | None = None) -> dict:
        """Read the budget a caller has left.

        `check()` is the one place a token is spent, and the HTTP host spends it
        once per request; a route that needed the numbers for its own headers had
        to be able to ask without paying again, or every budget would halve and
        this module would hold two views of one bucket."""
        now = time.time() if moment is None else moment
        left, opened, limit, window = self.state(bucket, client, now)
        return {"allowed": left >= 1, "limit": limit,
                "remaining": max(0, int(left)),
                "reset": max(0, int(round(window - (now - opened))))}

    def headers(self, verdict: dict) -> list[tuple[str, str]]:
        return [("RateLimit-Limit", str(verdict["limit"])),
                ("RateLimit-Remaining", str(verdict["remaining"])),
                ("RateLimit-Reset", str(verdict["reset"]))]


limiter = RateLimiter()


def client_ip(handler) -> str:
    """The address our own edge saw, never the address the caller claims.

    The bucket key used to be the *first* `X-Forwarded-For` entry, and that is a
    value any client types: three requests with three different made-up entries
    minted three fresh buckets and all answered `RateLimit-Remaining: 59`, so the
    application limiter was decoration. nginx sets `X-Real-IP` from `$remote_addr`
    and overwrites whatever the caller sent, which is exactly the address its own
    `limit_req` zone counts — so that header and nothing else decides who shares
    a budget, and only when the socket peer is loopback (i.e. the request really
    did come through the proxy we ship). A direct hit on :8080 from anywhere else
    trusts no forwarded header at all.

    Cloudflare sits in front of nginx now, and that changed what `$remote_addr`
    is: until the nginx `real_ip` patch landed, it was the Cloudflare edge
    IP, shared by every user behind that edge, so `X-Real-IP` keyed one
    bucket per edge instead of per user (browse = 1 req/s for all of them —
    scale bottleneck #1, 2026-11-20) and `CF-Connecting-IP` had to be read
    first. The patch has landed (live 2026-11-23: `real_ip_header
    CF-Connecting-IP` plus the full Cloudflare ranges, so `$remote_addr` —
    and therefore `X-Real-IP` — is the real user address on the Cloudflare
    path too, and nginx's own `limit_req` zone counts that same address).
    `CF-Connecting-IP` is now read only when `X-Real-IP` is absent, for an
    edge that forwards it without setting `X-Real-IP`: reading it first was
    a hole on the direct-IP path, where a client can type any value and
    nginx passes it through untouched, minting fresh buckets at will while
    nginx's own zone still counted the true peer. Same trust boundary as
    `X-Real-IP`: loopback peer only.

    This is not a trust decision about the response any more: the same leftmost
    read meant a Pakistani carrier-NAT user behind a shared proxy could be
    throttled by a stranger's chosen string, while the stranger went free.
    """
    peer = str(getattr(handler, "client_address", ("",))[0] or "")
    if peer and peer not in ("127.0.0.1", "::1"):
        return peer
    real = str(handler.headers.get("X-Real-IP") or "").strip()
    if real:
        return real
    connecting = str(handler.headers.get("CF-Connecting-IP") or "").strip()
    if connecting:
        return connecting
    forwarded = [entry.strip() for entry in
                 str(handler.headers.get("X-Forwarded-For") or "").split(",")]
    forwarded = [entry for entry in forwarded if entry]
    if forwarded:
        return forwarded[-1]
    return peer


# ── needles for the tests ────────────────────────────────────────────────────

def _has_service_index(conn) -> bool:
    """True when any index on download_sources covers its `service` column.

    SEC-02 (2026-11-24): the needle guard used to match the single index
    name `idx_sources_service`, which no schema ever created — so on every
    production-size DB the DISTINCT scan below was skipped and ~714 of 718
    services never reached the needle set. Match on coverage instead of
    on a name, so any index the schema (or a DBA) created counts,
    whatever it is called. Read-only introspection, safe on the mode=ro
    connection site_needles() opens.
    """
    try:
        names = [row[1] for row in
                 conn.execute("PRAGMA index_list('download_sources')")]
        for name in names:
            safe = str(name).replace('"', '""')
            for info in conn.execute(f'PRAGMA index_info("{safe}")'):
                if info[2] == "service":
                    return True
    except Exception:
        return False
    return False


def site_needles(db_path=None) -> frozenset[str]:
    """Every provenance token we can name: the frozen baseline, the domain
    registry, and whatever the live ledger records. For *detection*."""
    needles = set(BASE_NEEDLES)
    needles.update(_registry_needles())
    if db_path and Path(db_path).exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
                # Session 125: serve-path pragmas.
                db_pragmas.apply_serve_pragmas(conn)
                # Search-speed (2026-11-17): the projected text snapshot
                # carries the same source_site vocabulary the live DISTINCT
                # below reads (~40 rows vs a DISTINCT over 413k+
                # cat_work_sites, 5.8s at process start on the live
                # catalog, measured 2026-11-17). The snapshot is the fast
                # path; a stale or absent snapshot falls back to the live
                # scan, exactly like the download_sources snapshot below.
                # No UNATTRIBUTED filter here: site_needles is detection,
                # and 'vegamovies' is a site we scrape — only
                # site_text_needles (rewriting) excludes it.
                text_snapshot = _snapshot_text_needle_values(conn)
                if text_snapshot is not None:
                    for value in text_snapshot:
                        needles.add(str(value or "").strip().lower())
                else:
                    has_cat_sites = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cat_work_sites'"
                    ).fetchone()
                    if has_cat_sites:
                        for (value,) in conn.execute("SELECT DISTINCT source_site FROM cat_work_sites"):
                            needles.add(str(value or "").strip().lower())
                    else:
                        for (value,) in conn.execute("SELECT DISTINCT source_site FROM posts"):
                            needles.add(str(value or "").strip().lower())
                # For download_sources, scan when table is small or indexed; _registry_needles()
                # already carries all canonical hosters and services.
                # Session 147: the snapshot is the fast path — the projection
                # rebuilds `site_needle_values` when download_sources is final
                # (catalog_v2._finalize), so process start reads ~1,300 rows
                # instead of two DISTINCT scans over 4.45M rows (~12.8s per
                # fresh process, measured 2026-11-15). When the snapshot is
                # absent or stale, fall back to the live scan below.
                snapshot = _snapshot_needle_values(conn)
                if snapshot is not None:
                    needles.update(snapshot)
                else:
                    # SEC-02 (2026-11-24): the old guard matched the single
                    # index name `idx_sources_service`, which no schema ever
                    # created — so on every production-size DB the scan below
                    # was skipped and ~714 of 718 services never reached the
                    # needle set. Match on coverage instead: any index on
                    # download_sources that covers `service`, whatever it is
                    # called. The index itself is created by
                    # fast_fetch.init_db() as idx_sources_service.
                    has_service_idx = _has_service_index(conn)
                    sub_cnt = conn.execute("SELECT count(*) FROM (SELECT 1 FROM download_sources LIMIT 100000)").fetchone()[0]
                    if has_service_idx or sub_cnt < 100000:
                        for (value,) in conn.execute("SELECT DISTINCT service FROM download_sources"):
                            needles.add(str(value or "").strip().lower())
                        for (value,) in conn.execute(
                                "SELECT DISTINCT source_name FROM download_sources"):
                            head = re.match(r"\W*([A-Za-z][A-Za-z0-9\-]{4,})", str(value or ""))
                            if head:
                                needles.add(head.group(1).lower())
        except Exception:
            pass
    return frozenset(
        n for n in needles
        if n and len(n) >= 4 and n not in {"unknown", "null", "none"}
        and n not in GENERIC_TOKENS)


#: Snapshot of the download_sources vocabulary, rebuilt by the catalog
#: projection and read by site_needles() at process start.
SNAPSHOT_TABLE = "site_needle_values"
#: Snapshot of the source_site vocabulary, rebuilt alongside it and read
#: by site_text_needles() — the same stamp covers both tables.
TEXT_SNAPSHOT_TABLE = "site_text_needle_values"
SNAPSHOT_STAMP_KEY = "needle_snapshot_at"


def rebuild_site_needle_snapshot(conn) -> int:
    """Rebuild the needle-vocabulary snapshot from the live ledger.

    Runs inside the catalog projection (catalog_v2._finalize), when
    download_sources is final. Stores the raw `service` values and the
    head-token of each `source_name` — the same two DISTINCT queries
    site_needles() used to run live; the length/generic-token filter still
    applies at read time, in site_needles() itself. Alongside it, stores
    the `source_site` vocabulary site_text_needles() used to scan live
    from posts at every process start — from cat_work_sites when that
    table exists (413k rows on the live catalog vs 4.45M posts), else
    from posts; the UNATTRIBUTED default is filtered at read time, in
    site_text_needles() itself, exactly like the live scan. Returns the
    number of service-vocabulary values stored (the text count is not
    included). The caller commits. Returns 0 when there is no
    download_sources table to read (a fixture DB that never had one).
    """
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='download_sources'"
    ).fetchone()
    if not has_table:
        return 0
    conn.execute(
        "CREATE TABLE IF NOT EXISTS site_needle_values (value TEXT PRIMARY KEY)"
    )
    values = set()
    for (value,) in conn.execute("SELECT DISTINCT service FROM download_sources"):
        text = str(value or "").strip().lower()
        if text:
            values.add(text)
    for (value,) in conn.execute("SELECT DISTINCT source_name FROM download_sources"):
        head = re.match(r"\W*([A-Za-z][A-Za-z0-9\-]{4,})", str(value or ""))
        if head:
            values.add(head.group(1).lower())
    conn.execute("DELETE FROM site_needle_values")
    conn.executemany(
        "INSERT OR IGNORE INTO site_needle_values (value) VALUES (?)",
        [(v,) for v in sorted(values)],
    )
    # The text vocabulary alongside it (self-check 2026-11-16): the same
    # build, the same stamp — site_text_needles() reads this table instead
    # of scanning posts at process start. At projection time the scan
    # cost is fine; at serve time it was the other half of _ensure_schema's
    # ~14s fresh-process cost. A DB with neither cat_work_sites nor posts
    # stores an empty table, which reads as "no live vocabulary".
    text_values = set()
    has_cat_sites = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cat_work_sites'"
    ).fetchone()
    has_posts = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='posts'"
    ).fetchone()
    if has_cat_sites or has_posts:
        rows = conn.execute(
            "SELECT DISTINCT source_site FROM cat_work_sites" if has_cat_sites
            else "SELECT DISTINCT source_site FROM posts")
        for (value,) in rows:
            text = str(value or "").strip().lower()
            if text:
                text_values.add(text)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS site_text_needle_values (value TEXT PRIMARY KEY)"
    )
    conn.execute("DELETE FROM site_text_needle_values")
    conn.executemany(
        "INSERT OR IGNORE INTO site_text_needle_values (value) VALUES (?)",
        [(v,) for v in sorted(text_values)],
    )
    return len(values)


def _snapshot_values(conn, table):
    """One projected snapshot table, or None when absent or stale.

    Stale means its stamp does not match the projection's `projected_at`:
    the projection rebuilds the snapshot and stamps both in the same run,
    so a mismatch means a merge ran without the rebuild (or the rebuild
    failed and warned) and the live scan is the honest answer. Any error —
    a missing table, a missing meta key — also means None, never a crash:
    the caller falls back to the live scan.
    """
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not has_table:
            return None
        stamp = conn.execute(
            "SELECT value FROM cat_projection_meta WHERE key = 'needle_snapshot_at'"
        ).fetchone()
        projected = conn.execute(
            "SELECT value FROM cat_projection_meta WHERE key = 'projected_at'"
        ).fetchone()
        if not stamp or not projected or stamp[0] != projected[0]:
            return None
        return {str(row[0]) for row in conn.execute(
            f"SELECT value FROM {table}")}
    except Exception:
        return None


def _snapshot_needle_values(conn):
    """The projected service-vocabulary snapshot, or None when absent/stale."""
    return _snapshot_values(conn, SNAPSHOT_TABLE)


def _snapshot_text_needle_values(conn):
    """The projected source_site-vocabulary snapshot, or None when absent/stale."""
    return _snapshot_values(conn, TEXT_SNAPSHOT_TABLE)


#: `posts.source_site` also holds the literal 'vegamovies' as a schema default on
#: rows we could not attribute; that value is our own, not a claim about a title.
UNATTRIBUTED = "vegamovies"


def site_text_needles(db_path=None) -> frozenset[str]:
    """The conservative vocabulary for *rewriting* display text: the sites we
    scrape, their mirror domains, and the curated brand list — never a hoster
    identifier, which is too close to ordinary English."""
    needles = set(BASE_NEEDLES)
    needles.update(_registry_needles())
    if db_path and Path(db_path).exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
                # Session 125: serve-path pragmas.
                db_pragmas.apply_serve_pragmas(conn)
                # Self-check 2026-11-16: the projected snapshot is the fast
                # path — the projection rebuilds `site_text_needle_values`
                # when the ledger is final, so process start reads ~30 rows
                # instead of a DISTINCT scan over 4.45M posts. When the
                # snapshot is absent or stale, fall back to the live scan.
                snapshot = _snapshot_text_needle_values(conn)
                if snapshot is not None:
                    for value in snapshot:
                        text = str(value or "").strip().lower()
                        if text and text != UNATTRIBUTED:
                            needles.add(text)
                else:
                    # Prefer cat_work_sites (413k rows on the live catalog)
                    # over posts (4.45M) — the same preference site_needles()
                    # already makes; scan posts only when that table is absent.
                    has_cat_sites = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cat_work_sites'"
                    ).fetchone()
                    if has_cat_sites:
                        rows = conn.execute(
                            "SELECT DISTINCT source_site FROM cat_work_sites")
                    else:
                        rows = conn.execute(
                            "SELECT DISTINCT source_site FROM posts")
                    for (value,) in rows:
                        text = str(value or "").strip().lower()
                        if text and text != UNATTRIBUTED:
                            needles.add(text)
        except Exception:
            pass
    return frozenset(
        n for n in needles
        if n and len(n) >= 4 and n not in {"unknown", "null", "none"}
        and n not in GENERIC_TOKENS)


def _registry_needles() -> set:
    needles = set()
    registry = Path(__file__).with_name("domain_registry.json")
    if registry.exists():
        try:
            data = json.loads(registry.read_text(encoding="utf-8"))
            for name, entry in (data.get("sites") or {}).items():
                needles.add(str(name).lower())
                for mirror in entry.get("known_mirrors") or []:
                    host = str(mirror).split("//", 1)[-1].split("/", 1)[0].lower()
                    if "." in host:
                        # the full domain and its brand label — never the bare
                        # TLD, which is an ordinary English word ("bond", "rich")
                        needles.add(host)
                        needles.add(host.rsplit(".", 2)[-2] if host.count(".") >= 2
                                    else host.split(".", 1)[0])
        except Exception:
            pass
    return needles


# ---------------------------------------------------------------------------
# Cross-origin policy: the other half of the same rule
# ---------------------------------------------------------------------------

#: CORS, per API_V2.md §16.7: an explicit allow-list, never `*`. A wildcard let any
#: website read the catalog straight from a visitor's browser and re-publish it — the
#: exact "other person uses our API in their own app" hole the owner ruled out. Our real
#: clients need nothing here: the Android app is a native HTTP client that sends no
#: `Origin`, and the dashboard is served by this same origin. Add an exact origin to this
#: set only when a third-party web client is authorised.
CORS_ALLOW_ORIGINS: frozenset[str] = frozenset()


def cors_headers_for(origin: str) -> list[tuple[str, str]]:
    """The two headers that make one allow-listed browser origin happy, or none.

    A refused origin gets no header at all, so the browser blocks it and our answer is
    carried by absence — the same trick the adult rule uses for a 404.
    """
    if origin and origin in CORS_ALLOW_ORIGINS:
        return [("Access-Control-Allow-Origin", origin), ("Vary", "Origin")]
    return []
