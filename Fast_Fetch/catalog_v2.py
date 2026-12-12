#!/usr/bin/env python3
"""
catalog_v2.py — Canonical catalog projection over the per-site ingest ledger.

Layer 0 (posts / releases / download_sources / post_sources) stores what each site
said. This module derives Layer 1: works, seasons, episodes, prints (releases),
links, tracks and entitlements — structured, ranked and rebuildable.

The projection is idempotent: rebuilding it from an unchanged ledger produces the
same rows. Nothing here ever mutates Layer 0.

`apply_evidence()` closes the other half: it folds measured probe samples — the
`cat_link_evidence` journal and/or `link_health.ProbeResult`s handed in by the
operator — onto the owning `cat_links` row as a rolling EWMA blend, so a link's
`state`, timings and `rank_score` can be healed without re-projecting the catalog.
It reads the journal and writes the projection; it never opens a socket.

Standard Library only. Zero external pip packages.
"""

from __future__ import annotations

import json
import os
import re
import dataclasses
import sqlite3
import time
from pathlib import Path

import poster_guard
import title_clean_fast as title_clean  # Rust when flagged, else title_clean

BASE_DIR = Path(__file__).parent.resolve()

#: A full rebuild of the production catalog runs for hours on this one-CPU box and
#: printed nothing until it finished, so an operator could not tell progress from a
#: hang. Setting `RADD_PROJECT_PROGRESS=N` reports each stage and a work counter
#: every N works; unset means silent, which keeps the test output clean.
PROGRESS_EVERY = int(os.environ.get("RADD_PROJECT_PROGRESS") or 0)


def _progress(message: str) -> None:
    if PROGRESS_EVERY:
        print(f"[.] {message}", flush=True)


def _stage(conn: sqlite3.Connection, label: str) -> None:
    """Commit one finalize stage and push the WAL back into the database file.

    Finalize used to run as one transaction, so a full rebuild grew the write-ahead log
    past 3 GB and then every read SQLite performed had to consult that log — the
    roll-ups slowed to a crawl precisely because earlier roll-ups had filled the journal.
    Committing per stage bounds the log, and it means a failure costs one stage instead of
    the whole projection. A checkpoint is advisory: an in-memory or busy database simply
    keeps its journal, which is correct and must not abort the rebuild.
    """
    conn.commit()
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass
    _progress(f"finalize: {label}")

#: v2 -> the link-state vocabulary changed under `link_state.py`: `cat_links.state`
#: now defaults to 'unchecked' (never probed) instead of claiming 'active', and every
#: projected link carries `ledger_link_id` so a verdict can reach it without a rebuild.
#: v3 -> Multimovies work-metadata columns (2026-12-10, D3 audit): the 8 scalars
#: on `cat_works` plus the 4 relation tables in WORK_METADATA_DDL.
SCHEMA_VERSION = 3
MAX_ENUMERATED_EPISODES = 120

#: Season spans the resolution-as-range misread minted ("Episode 01 - 1080p"
#: -> range 1-108; 480p -> 1-480; 720p -> 1-720). A season whose highest
#: episode is exactly one of these, while per-episode prints (and any pack
#: label's own span hint) prove a shorter season, carries phantom episodes
#: beyond the proven span — see `_prune_pack_phantom_links`.
PHANTOM_EPISODE_SPANS = (108, 480, 720)

#: The four §16.2 version groups, exactly as `api_v2.py` folds them into an ETag.
#: Stored in `cat_projection_meta` under `catalog_rev` / `health` / `offsets_rev`
#: / `entitlements_rev`; `projection_versions()` republishes the health group
#: under its wire name `health_rev` so a consumer never has to know which meta
#: key happened to be written first.
REVISION_KEYS = ("catalog_rev", "health_rev", "offsets_rev", "entitlements_rev")
_HEALTH_META_KEY = "health"

#: §11.2's interim display ordering, now materialized in
#: `cat_entitlements.display_priority` (lower shown first).
DISPLAY_PRIORITY = {"free": 10, "ads": 20, "flatrate": 30, "rental": 40, "purchase": 50}
_ENTITLEMENT_MODELS = tuple(sorted(DISPLAY_PRIORITY))

#: Reports for one pack offset must reach this many votes before a *different*
#: report can be refused as a minority (§4.3: "a single wrong report cannot
#: silently shift everyone's playback"). Below the quorum the newest report still
#: wins so an early misreport stays cheap to correct.
OFFSET_QUORUM = 3

_SERIES_TYPES = {"series", "complete_season", "ongoing_season", "anime", "miniseries"}

_WORK_TYPE_BY_CONTENT = {
    "movie": "movie",
    "series": "series",
    "complete_season": "series",
    "ongoing_season": "series",
    "anime": "anime",
    "documentary": "documentary",
    "sport_event": "sport_event",
    "music_video": "music_video",
}

_DOWNLOAD_ONLY_SERVICES = {
    "mega", "1fichier", "megaup", "mediafire", "katfile", "direct_download",
    "clicknupload", "multiup", "ddownload", "desiupload", "userscloud", "hexload",
    "uptobox", "send", "uploadbuzz", "uploadever", "drop", "uploadhub", "sharer",
    "dl6", "dl9", "vikingfile", "hubfiles", "uptomega", "bbupload", "mobilejsr",
    "9xupload", "ww", "rapidgator", "nitroflare", "turboBit", "filecore",
}
# Player iframes: the app shows them in a WebView, never in ExoPlayer.
_EMBED_SERVICES = {
    "cineverse", "vidrift", "vidout", "vidbolt", "filmu", "gd-mirror", "gdmirror",
    "1xplayer", "iqsmart", "screenscape", "nxstream", "vidzee-mirror", "vidsrc",
    "rpmplay", "doodstream", "streamtape", "vidoza", "videobin", "stream",
    "userscloud_stream", "mixdrop", "updown", "fembed", "mystream", "vididyar",
    "filepress_embed", "openload", "nosvideo", "vshare", "daplay", "vidlink",
    "netu", "okru", "mixdrop", "dood", "ibb", "vidcloud", "vidsrcme", "vid2cloud",
    "razerstream", "razorcloud", "streambd", "bunnystream", "fslspace", "hubcloud_page",
    "jsmwatch", "streamwish", "filemoon", "voxcdn", "swishstream",
}
# Embed services our own server can unwrap (Session 107, Phase D item 6): the
# stored URL is an embed page, but `resolve_live_source` turns it into a real
# playlist or file, so the projection must say `resolve_required` — "run the
# JIT resolver first" — never `webview`, which told the app the copy could not
# play at all. Membership is earned by a resolver branch, not by a guess:
# cineverse/vidrift/vidbolt/filmu/iqsmart ride Stage-1 backends (modiplay,
# vidrift, vidbolt, vidly, streamhg — cineverse rows on the live copy sit on
# *.modiplay.xyz hosts, 70,050 of them); streamtape/stream/streamwish/mixdrop/
# voe/vidhide/1xplayer/uploadflix carry a Stage-2 `elif` keyed on the service
# name (Sessions 103/104b). mxdrop and animahd-player joined in the 2026-11-13
# gate follow-ups (unwrap_mxdrop / unwrap_animahd — Phase C items 5-7, main
# e44560dc): mxdrop's /e/ pages were classifying embed/webview until this;
# animahd-player rows are url-typed and already resolve_required by shape,
# but membership here is what flips an iframe-typed row from external to
# resolve in `viewer.link_view`, and keeps this set the complete resolver
# registry. Two of them never classify as embed — vidhide and
# uploadflix are not in `_EMBED_SERVICES`, so their URLs fall through to
# `cloud_page`/`resolve_required` by shape — and their membership here only
# changes the v1 iframe mapping (`viewer.link_view`). Deliberately absent:
# vidoza/filemoon (host down / TCP reset / stdlib-blocked crypto),
# and every other embed service, which has no server-side unwrapper — those
# stay `webview`, honestly unplayable in the app player. `mobilejsr` is a
# download family (`_DOWNLOAD_ONLY_SERVICES`), not an embed, and stays out.
# vidout IS present: it resolves through the Phase C item 3 chain (wecollege
# -> GitHub API -> rotating HLS CDN, unwrap_vidout, main 9cf61b3f), NOT
# through the old vidmmo.com page scrape — the m3u8 there is a
# same-for-every-title stub on a DNS-dead host. doodstream IS present since
# Phase C item 6 (unwrap_doodstream — fixture-tested only, not live-verified).
# streamhg/earnvids rows saved direct (hanerix/callistanise player pages)
# resolve through the Stage-1 VidHide decoder (H3, 2026-12-09), so they
# join the set on the same membership rule as the other Stage-1 backends.
_SERVER_RESOLVABLE_SERVICES = frozenset({
    "cineverse", "vidrift", "vidbolt", "filmu", "iqsmart",
    "streamtape", "stream", "streamwish", "mixdrop", "voe", "vidhide",
    "1xplayer", "uploadflix", "vidout", "doodstream",
    "mxdrop", "animahd-player", "streamhg", "earnvids",
})
_BRIDGE_SERVICES = {
    "shortink", "shortlink", "linkvertise", "ezylink", "vlink", "shrinkme", "urlshort",
    "gpdl", "hubcloud_bridge", "linkrit", "conlinks", "rokss", "kutt",
}
# Services whose final_url is a real byte endpoint (no page, no token hop).
_FILE_SERVICES = {
    "google_cdn", "fsl_r2", "pixeldrain", "hubcloud_10g", "fastdl", "dl-fastdlserver-site",
    "vegadrive", "superduperload", "razorshell", "direct_cloud",
}

_HLS_MARKERS = (".m3u8", "mpegurl", "playlist", "/hls/")
#: A DASH manifest is its own medium: the reader Media3 picks, the bytes on the
#: wire and the MIME the server stores all differ from HLS. It was folded into
#: `_HLS_MARKERS` while the projection had no `dash` word to give it (audit
#: Top-20 #1) — declaring an `.mpd` as `hls` is the same wrong-reader failure in
#: a different spelling.
_DASH_MARKERS = (".mpd",)
_MEDIA_MARKERS = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".ts", ".m3u8")
_FILE_HOST_MARKERS = (
    "cloudflarestorage", "video-downloads.googleusercontent", "r2.dev", "backblazeb2",
    "/api/file/", "/direct/", "/raw/", "/stream/", ".drive.google.com/uc",
)
_ARCHIVE_MARKERS = (".zip", ".rar", ".7z", ".tar", ".gz", "/download?", "?download=")
_BRIDGE_MARKERS = ("/redirect", "linkrit", "?id=", "gpdl.", "/get/", "/token/", "shortur")
_EMBED_HOST_RE = re.compile(r"https?://(?:embed|players?|watches?|streamers?|vd)[0-9]*\.[^/]+")


def _looks_like_file(url: str) -> bool:
    low = (url or "").lower()
    path = low.split("?", 1)[0]
    return path.endswith(_MEDIA_MARKERS) or any(m in low for m in _FILE_HOST_MARKERS)


#: G1.1 (2026-12-05): the interim adult denylist table, kept as its own
#: constant so test fixtures that hand-build the schema can create exactly
#: this table without executing the whole DDL (which would mint every cat_*
#: table). The comment explaining the table lives with its use in DDL below.
ADULT_DENYLIST_DDL = """CREATE TABLE IF NOT EXISTS adult_denylist (
    work_id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    decided_at TEXT NOT NULL
);"""


#: Multimovies work-metadata relations (2026-12-10, D3 audit): the three
#: fields that are relations, not scalars — cast-with-roles, franchise
#: membership, and "You Might Also Like" recommendations. Kept as its own
#: constant, like ADULT_DENYLIST_DDL, so `ensure_schema()` (fresh DBs) and
#: `_migrate_work_metadata()` (existing DBs) execute exactly the same
#: statements. No REFERENCES clauses, matching the other cat_* tables:
#: the app runs with foreign keys off and resolves ids in code.
#: `cat_work_cast` keeps `cast_names` (names only) as the list/search
#: column; this table is the detail-page structure (actor -> character).
#: `character_name` is NULL when only the actor is known. `cat_franchise`
#: is the registry of MM /collection/* pages (Marvel, DC, ...); a work can
#: sit in several. Recommendations reference works only — a "You Might
#: Also Like" target that has no cat_works row yet is skipped at import
#: and logged, never stored as a dangling id.
WORK_METADATA_DDL = """CREATE TABLE IF NOT EXISTS cat_work_cast (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id INTEGER NOT NULL,
    actor_name TEXT NOT NULL,
    character_name TEXT,
    billing_order INTEGER,
    source_site TEXT,
    updated_at REAL NOT NULL,
    UNIQUE (work_id, actor_name, character_name)
);
CREATE TABLE IF NOT EXISTS cat_franchise (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    source_site TEXT,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS cat_work_franchise (
    work_id INTEGER NOT NULL,
    franchise_id INTEGER NOT NULL,
    source_site TEXT,
    updated_at REAL,
    PRIMARY KEY (work_id, franchise_id)
);
CREATE TABLE IF NOT EXISTS cat_work_recommendation (
    work_id INTEGER NOT NULL,
    recommended_work_id INTEGER NOT NULL,
    rank INTEGER NOT NULL DEFAULT 0,
    source_site TEXT,
    updated_at REAL,
    PRIMARY KEY (work_id, recommended_work_id),
    CHECK (work_id <> recommended_work_id)
);
CREATE INDEX IF NOT EXISTS idx_cat_work_cast_work
    ON cat_work_cast(work_id, billing_order);
CREATE INDEX IF NOT EXISTS idx_cat_work_franchise_work
    ON cat_work_franchise(work_id);
CREATE INDEX IF NOT EXISTS idx_cat_work_franchise_franchise
    ON cat_work_franchise(franchise_id);
CREATE INDEX IF NOT EXISTS idx_cat_work_recommendation_work
    ON cat_work_recommendation(work_id, rank);
CREATE INDEX IF NOT EXISTS idx_cat_work_recommendation_target
    ON cat_work_recommendation(recommended_work_id);
"""


DDL = f"""
CREATE TABLE IF NOT EXISTS cat_works (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    original_title TEXT,
    year INTEGER,
    work_type TEXT NOT NULL DEFAULT 'unknown',
    is_animated INTEGER NOT NULL DEFAULT 0,
    is_18_plus INTEGER NOT NULL DEFAULT 0,
    -- G3 (2026-12-06): precomputed safety columns (plan §3.1, G1.1 final
    -- design). The API's safety recheck reads these two columns only — never
    -- a request-time ledger scan. `has_flagged_source` is the G1.1 denylist
    -- derivation, precomputed at projection time: 1 when the work has any
    -- flagged folded post or any post from an adult-only-domain host (see
    -- `_has_flagged_source`). `safety_change_id` is a per-work change
    -- counter: +1 only when the computed safety state differs from the
    -- stored one, so a recheck can tell "nothing changed" from one integer.
    -- `classification_state` is deliberately NOT here: that backfill is
    -- Phase 1 §1.5, not this build.
    has_flagged_source INTEGER NOT NULL DEFAULT 0,
    safety_change_id INTEGER NOT NULL DEFAULT 0,
    synopsis TEXT,
    genres TEXT,
    languages TEXT,
    country TEXT,
    industry TEXT,
    imdb_rating REAL,
    imdb_id TEXT,
    tmdb_id INTEGER,
    -- Multimovies metadata scalars (2026-12-10, D3 audit
    -- ~/workspace/metadata-lane-D3-multimovies-audit-20261210.md): filled
    -- from title-page scrapes (JSON-LD / spec block), NOT from /api/search
    -- (which returns a rating and nothing else). All nullable: a work
    -- without the field keeps NULL, never a guessed value.
    -- trailer_youtube_id stores the 11-char YouTube ID only (the app
    -- embeds it); the full URL is rebuildable and never stored.
    -- first_aired is ISO YYYY-MM-DD TEXT, matching posts.release_date /
    -- cat_episodes.air_date. series_status is the MM spec-block Status
    -- ("TV Series" / "Playing"); the name is `series_status`, not `status`,
    -- because `status` already means operational state on download_sources
    -- and friends. writer is Cinemeta-only (MM publishes no writer) and
    -- stays NULL until that enrichment lands — see
    -- ~/workspace/multimovies-schema-design-20261210.md.
    -- None of these columns is published to the API: a new column is
    -- invisible until deliberately added to a VIEWS allowlist (redact.py).
    tmdb_rating REAL,
    vote_count INTEGER,
    trailer_youtube_id TEXT,
    network TEXT,
    content_rating TEXT,
    writer TEXT,
    series_status TEXT,
    first_aired TEXT,
    tvdb_id TEXT,
    runtime_minutes INTEGER,
    director TEXT,
    cast_names TEXT,
    -- Auto-grow pipeline (2026-12-07, design §6): per-work dub status —
    -- 'dual' (Hindi + English tracks), 'hindi_dubbed' (Hindi dubbed only),
    -- 'not_hindi_dubbed' (not Hindi dubbed). Required by the extended
    -- meta-complete bar; NULL means undetermined (the title stays out until
    -- the pipeline derives it — never guessed). Plain TEXT on purpose, no
    -- CHECK: fixtures bulk-fill unmentioned TEXT columns with '' and a
    -- CHECK would break them (test_dedup_fold). The value set is enforced
    -- in code — derive_dub_status only ever returns the three values.
    -- Not published to the API.
    dub_status TEXT,
    poster_url TEXT,
    backdrop_urls TEXT,
    site_count INTEGER NOT NULL DEFAULT 1,
    release_count INTEGER NOT NULL DEFAULT 0,
    episode_count INTEGER NOT NULL DEFAULT 0,
    max_resolution TEXT,
    best_quality_score INTEGER NOT NULL DEFAULT 0,
    available_stream INTEGER NOT NULL DEFAULT 0,
    available_download INTEGER NOT NULL DEFAULT 0,
    -- Serve gate (2026-12-11, owner perfection order): 1 only when the
    -- work is proven — core metadata present (title/year/guard-clean
    -- poster) AND >= 1 verified-active link with a real play+download
    -- path on a non-suspect print. Maintained by serve_gate.refresh_proven
    -- (projection finalize + link-state sync); read by the serve clause
    -- only while app_remote_config.feature_serve_gate = 1 (default OFF).
    proven INTEGER NOT NULL DEFAULT 0,
    identity_suspect INTEGER NOT NULL DEFAULT 0,
    entitlement_model TEXT NOT NULL DEFAULT 'free',
    first_seen_at REAL,
    updated_at REAL NOT NULL,
    source_rev INTEGER NOT NULL DEFAULT 0
);

{WORK_METADATA_DDL}
CREATE TABLE IF NOT EXISTS cat_work_aliases (
    work_id INTEGER NOT NULL,
    alias TEXT NOT NULL,
    locale TEXT,
    source_site TEXT,
    kind TEXT NOT NULL DEFAULT 'aka',
    PRIMARY KEY (work_id, alias, source_site)
);

-- G1.1 (2026-12-05): the interim adult denylist — public works
-- (`cat_works.is_18_plus = 0`) that contain >= 1 flagged folded post. The
-- public-visibility predicate for WORKS (`redact.adult_work_clause`, used by
-- `api_v2.adult_scope` and `catalog_api._adult_clause`) excludes these
-- work_ids. The projector does NOT read this table and must KEEP the works,
-- flagged, or the work_id references break.
-- INTERIM per Claude flag 5b (plan v2.2 closure): the final design is a
-- PRECOMPUTED column on `cat_works` (e.g. `has_flagged_source`) maintained by
-- the merge/projector path when classifications change, replacing the
-- denylist-table read. That path does not exist yet (no scheduler daemon, no
-- change journal, no merge-time classification hook — gates G3/G5), so until
-- it does this small static table — maintained by `adult_denylist.py`, which
-- re-derives the exposed set and upserts it — is the maintenance mechanism.
-- A 35-row static-table lookup is NOT a request-time ledger read, which §3.1
-- forbids; the predicate never touches `posts`/`releases`/`download_sources`.
-- The table is deliberately NOT one of the tables `project()` rebuilds, so a
-- re-projection never wipes it.
{ADULT_DENYLIST_DDL}

CREATE TABLE IF NOT EXISTS cat_work_sites (
    work_id INTEGER NOT NULL,
    source_site TEXT NOT NULL,
    post_id INTEGER NOT NULL,
    page_url TEXT NOT NULL,
    page_title TEXT,
    page_content_type TEXT,
    last_seen_at REAL,
    PRIMARY KEY (work_id, page_url)
);

CREATE TABLE IF NOT EXISTS cat_seasons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id INTEGER NOT NULL,
    number INTEGER NOT NULL,
    season_type TEXT NOT NULL DEFAULT 'regular',
    title TEXT,
    episode_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE (work_id, number, season_type)
);

CREATE TABLE IF NOT EXISTS cat_episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id INTEGER NOT NULL,
    season_id INTEGER NOT NULL,
    number INTEGER NOT NULL,
    absolute_number INTEGER,
    title TEXT,
    air_date TEXT,
    runtime_minutes INTEGER,
    best_release_id INTEGER,
    UNIQUE (season_id, number)
);

CREATE TABLE IF NOT EXISTS cat_parts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id INTEGER NOT NULL,
    number INTEGER NOT NULL,
    title TEXT,
    UNIQUE (work_id, number)
);

CREATE TABLE IF NOT EXISTS cat_releases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id INTEGER NOT NULL,
    season_number INTEGER,
    part_number INTEGER,
    label TEXT,
    source_site TEXT,
    origin_url TEXT,
    coverage_type TEXT NOT NULL DEFAULT 'whole_work',
    episode_range TEXT,
    resolution TEXT,
    quality_label TEXT,
    source_tag TEXT,
    codec TEXT,
    bit_depth INTEGER NOT NULL DEFAULT 0,
    hdr TEXT,
    container TEXT,
    edition TEXT,
    print_version INTEGER NOT NULL DEFAULT 0,
    release_group TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    size_per_episode_bytes INTEGER NOT NULL DEFAULT 0,
    audio_languages TEXT,
    audio_channels TEXT,
    audio_codecs TEXT,
    dual_audio INTEGER NOT NULL DEFAULT 0,
    subtitle_mode TEXT,
    subtitle_languages TEXT,
    watermarked INTEGER NOT NULL DEFAULT 0,
    official_print INTEGER NOT NULL DEFAULT 0,
    quality_score INTEGER NOT NULL DEFAULT 0,
    identity_suspect INTEGER NOT NULL DEFAULT 0,
    link_count INTEGER NOT NULL DEFAULT 0,
    streamable_count INTEGER NOT NULL DEFAULT 0,
    downloadable_count INTEGER NOT NULL DEFAULT 0,
    flags TEXT,
    descriptor_json TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS cat_release_episodes (
    release_id INTEGER NOT NULL,
    episode_id INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    offset_seconds INTEGER,
    chapter_title TEXT,
    PRIMARY KEY (release_id, episode_id)
);

CREATE TABLE IF NOT EXISTS cat_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id INTEGER NOT NULL,
    work_id INTEGER NOT NULL,
    ledger_link_id INTEGER,
    source_site TEXT,
    service TEXT,
    source_name TEXT,
    kind TEXT NOT NULL DEFAULT 'unknown',
    url TEXT,
    final_url TEXT,
    resource_id TEXT,
    playability TEXT NOT NULL DEFAULT 'unknown',
    -- 'unchecked' is the honest default: a link nobody has knocked on has no
    -- verdict. 'active' must be EARNED by link_state.propagate(), never inherited
    -- from a scraper's guess (HANDOFF_audit.md defect D7).
    state TEXT NOT NULL DEFAULT 'unchecked',
    resumable INTEGER NOT NULL DEFAULT 0,
    accepts_ranges INTEGER NOT NULL DEFAULT 0,
    cors_open INTEGER NOT NULL DEFAULT 0,
    ephemeral INTEGER NOT NULL DEFAULT 0,
    expires_at REAL,
    protocol TEXT,
    content_type TEXT,
    size_bytes INTEGER,
    latency_ms INTEGER,
    speed_mbps REAL,
    http_status INTEGER,
    last_evidence_at REAL,
    rank_score INTEGER NOT NULL DEFAULT 0,
    tier INTEGER NOT NULL DEFAULT 2,
    UNIQUE (release_id, url)
);

CREATE TABLE IF NOT EXISTS cat_link_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    link_id INTEGER NOT NULL,
    probed_at REAL NOT NULL,
    ok INTEGER NOT NULL,
    protocol TEXT,
    http_status INTEGER,
    content_type TEXT,
    size_bytes INTEGER,
    latency_ms INTEGER,
    speed_mbps REAL,
    accepts_ranges INTEGER,
    error TEXT
);

-- Ordered by (link_id, probed_at) because `apply_evidence()` folds one link's
-- journal in time order on every run. Both columns are original, so this index
-- is safe inside the script above -- never put an index on a column a later
-- migration adds here (that is what broke site upgrades once: the script would
-- fail on a column that only exists after the ALTER pass has run).
CREATE INDEX IF NOT EXISTS idx_cat_link_evidence_link
    ON cat_link_evidence(link_id, probed_at);

CREATE TABLE IF NOT EXISTS cat_entitlements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id INTEGER,
    release_id INTEGER,
    model TEXT NOT NULL DEFAULT 'free',
    display_priority INTEGER NOT NULL DEFAULT 10,
    price_minor INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'INR',
    region TEXT,
    geo_allow TEXT,
    geo_deny TEXT,
    valid_from REAL,
    valid_until REAL,
    rental_hours INTEGER,
    ownership TEXT NOT NULL DEFAULT 'permanent',
    requires_account INTEGER NOT NULL DEFAULT 0,
    requires_age_gate INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    UNIQUE (work_id, release_id, model, region)
);

CREATE TABLE IF NOT EXISTS cat_review_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    work_id INTEGER,
    release_id INTEGER,
    page_url TEXT,
    detail TEXT,
    raised_at REAL NOT NULL,
    resolved_at REAL
);

CREATE TABLE IF NOT EXISTS cat_projection_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- Learned pack offsets live here, NOT in cat_release_episodes, because the
-- projection rewrites that table on every rebuild. Keyed by stable identity.
CREATE TABLE IF NOT EXISTS cat_offsets (
    work_key TEXT NOT NULL,
    season_number INTEGER NOT NULL DEFAULT 0,
    episode_number INTEGER NOT NULL,
    release_label TEXT NOT NULL DEFAULT '',
    offset_seconds INTEGER NOT NULL,
    chapter_title TEXT,
    confirmed_by INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (work_key, season_number, episode_number, release_label)
);

-- Every competing offset ever reported for one (work, season, episode, label), so
-- `record_offset()` can pick a majority instead of trusting the last writer
-- (API_V2.md §4.3). Durable like `cat_offsets`: never in `_reset()`.
CREATE TABLE IF NOT EXISTS cat_offset_votes (
    work_key TEXT NOT NULL,
    season_number INTEGER NOT NULL DEFAULT 0,
    episode_number INTEGER NOT NULL,
    release_label TEXT NOT NULL DEFAULT '',
    offset_seconds INTEGER NOT NULL,
    votes INTEGER NOT NULL DEFAULT 1,
    updated_at REAL NOT NULL,
    PRIMARY KEY (work_key, season_number, episode_number, release_label, offset_seconds)
);

-- Admin-written entitlement offers, keyed by stable identity (work_key, not the
-- churning `cat_works.id`) exactly like `cat_offsets`, so a paid row survives a
-- rebuild and is re-applied onto `cat_entitlements` by `_finalize()`.
CREATE TABLE IF NOT EXISTS cat_entitlement_rules (
    work_key TEXT NOT NULL,
    release_label TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL,
    price_minor INTEGER NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'INR',
    region TEXT NOT NULL DEFAULT '',
    geo_allow TEXT,
    geo_deny TEXT,
    valid_from REAL,
    valid_until REAL,
    rental_hours INTEGER,
    ownership TEXT NOT NULL DEFAULT 'permanent',
    requires_account INTEGER NOT NULL DEFAULT 0,
    requires_age_gate INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL,
    PRIMARY KEY (work_key, release_label, model, region)
);

-- old `cat_*` row id -> new one for the rebuild that replaced it, by stable key
-- (work_key / natural print tuple / url). Traceability for caches that persisted
-- numeric ids (API_V2.md §3); append-only across revs, never in `_reset()`.
CREATE TABLE IF NOT EXISTS cat_id_map (
    kind TEXT NOT NULL,
    old_id INTEGER NOT NULL,
    new_id INTEGER NOT NULL,
    rev INTEGER NOT NULL,
    PRIMARY KEY (kind, rev, old_id)
);

-- Durable "a human already decided this" record for the review queue, keyed by
-- (kind, work_key, signature) instead of the churning queue row id, so a
-- resolution survives `_reset()` re-minting the same row on every rebuild.
CREATE TABLE IF NOT EXISTS cat_review_resolutions (
    kind TEXT NOT NULL,
    work_key TEXT NOT NULL,
    signature TEXT NOT NULL,
    resolved_at REAL NOT NULL,
    PRIMARY KEY (kind, work_key, signature)
);

-- Skip Intro / Skip Recap segments (MX #4, 2026-11-19): community-verified
-- intro / recap / credits / preview windows from TheIntroDB
-- (https://api.theintrodb.org/v3/media?tmdb_id=...&season=..&episode=..).
-- One row per (work, season, episode, type); `end_ms` NULL means "to the
-- end of the file" (credits usually have no end). Movies carry
-- season_number = episode_number = -1 (the "not applicable" sentinel:
-- NULL would defeat the UNIQUE constraint, and 0 is a real season for
-- specials). Populated by `backfill_segments.py`, never by the projection
-- — durable like `cat_offsets`, never in `_reset()`. Timings are
-- per-episode: a season-pack file starts at the pack's beginning, so
-- `play_bundle` shifts every window by the episode's `offset_seconds`
-- inside the pack and omits segments entirely when that offset is
-- unknown — a wrongly placed Skip button is worse than none.
CREATE TABLE IF NOT EXISTS cat_media_segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id INTEGER NOT NULL,
    tmdb_id INTEGER,
    media_type TEXT NOT NULL DEFAULT 'tv',
    season_number INTEGER,
    episode_number INTEGER,
    segment_type TEXT NOT NULL,
    start_ms INTEGER NOT NULL,
    end_ms INTEGER,
    source TEXT NOT NULL DEFAULT 'theintrodb',
    fetched_at REAL NOT NULL,
    UNIQUE (work_id, season_number, episode_number, segment_type)
);

-- One row per (tmdb_id, season, episode) the backfill has asked TheIntroDB
-- about, so a 404 (`not_found`) is not re-queried on every run — only
-- re-checked after `--recheck-days` (default 30). `found` rows are only a
-- receipt; the segments themselves live in `cat_media_segments`. Movies
-- use the same -1 sentinel as the segments table.
CREATE TABLE IF NOT EXISTS cat_media_segment_lookups (
    tmdb_id INTEGER NOT NULL,
    season_number INTEGER,
    episode_number INTEGER,
    status TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    PRIMARY KEY (tmdb_id, season_number, episode_number)
);

CREATE INDEX IF NOT EXISTS idx_cat_media_segments_work
    ON cat_media_segments(work_id, season_number, episode_number);
CREATE INDEX IF NOT EXISTS idx_cat_media_segments_tmdb
    ON cat_media_segments(tmdb_id, season_number, episode_number);

CREATE INDEX IF NOT EXISTS idx_cat_works_title ON cat_works(title, year);
CREATE INDEX IF NOT EXISTS idx_cat_works_type ON cat_works(work_type, is_18_plus);
CREATE INDEX IF NOT EXISTS idx_cat_works_browse ON cat_works(updated_at DESC);
-- Appetize FAILED 2 (2026-11-12): `catalog_rev` is `MAX(source_rev)` and runs
-- on every v2 GET; without an index it is a full scan of `cat_works`
-- (0.25-0.37 s measured on 197k rows, 1-vCPU box). The index makes it a
-- seek on the last entry. `fast_fetch.init_db` mints the same index on the
-- live DB; this is the rebuild path.
CREATE INDEX IF NOT EXISTS idx_cat_works_source_rev ON cat_works(source_rev);
CREATE INDEX IF NOT EXISTS idx_cat_releases_work ON cat_releases(work_id, quality_score DESC);
CREATE INDEX IF NOT EXISTS idx_cat_links_release ON cat_links(release_id, rank_score DESC);
CREATE INDEX IF NOT EXISTS idx_cat_links_state ON cat_links(state, playability);
-- Blitz assign tier 4 (aging verified-active recheck) seeks
-- state='active' AND last_evidence_at < cutoff, oldest first.
CREATE INDEX IF NOT EXISTS idx_cat_links_state_evidence
    ON cat_links(state, last_evidence_at);
-- v2-listing two-step (2026-11-10): the grid's three live-link COUNTs and the
-- `available` facet's EXISTS all filter `cat_links` by work_id, and no index
-- led with it — each COUNT was a full scan (or a bad state-index walk: one
-- work's live_stream COUNT measured 29s) of the 3.8M-row table, which is what
-- made /api/v2/browse and /api/v2/search hang. (work_id, playability, state)
-- answers all three COUNTs from the index alone: work_id seeks the work,
-- playability takes the IN list, state is filtered from the index rows.
CREATE INDEX IF NOT EXISTS idx_cat_links_work ON cat_links(work_id, playability, state);
CREATE INDEX IF NOT EXISTS idx_cat_links_ledger ON cat_links(ledger_link_id);
CREATE INDEX IF NOT EXISTS idx_cat_episodes_work ON cat_episodes(work_id, number);

-- The v1↔v2 bridge: `cat_work_sites.post_id` is the column the v1 lists
-- use to reach a post's work. `/api/v1/posts?sort=released` excludes a
-- post whose work is flagged via `NOT EXISTS (... s.post_id = p.id ...)`
-- (see `viewer.api_v1_get_posts`); without this index that seek is a
-- full scan of the bridge per dated row. The index lived only in the
-- owner-scheduled `migrate_search_indexes.py` before — it is in the
-- schema now, so any database this code builds has it (the live catalog
-- already does). Additive, `IF NOT EXISTS`, no behaviour change.
CREATE INDEX IF NOT EXISTS idx_cat_work_sites_post ON cat_work_sites(post_id);
-- Covering twin (2026-12-12 speed lane): the v1 visibility COUNT probes
-- this bridge twice per post and needs work_id each time; (post_id,
-- work_id) answers from the index alone. The narrow index above stays
-- for databases that already carry it; new builds get both, the write
-- cost is one small index on a projection table.
CREATE INDEX IF NOT EXISTS idx_cat_work_sites_post_work
    ON cat_work_sites(post_id, work_id);

-- The two join directions the roll-ups and Layer-2 reads actually ask about, which the
-- composite primary keys do not lead with. `cat_release_episodes` is keyed
-- (release_id, episode_id), so "which prints cover this episode" — asked once per episode
-- by `best_release_id` — scanned the whole table every time; `cat_review_queue` had no
-- index at all, so stamping `identity_suspect` scanned it once per print. With 1.3M prints
-- and a million episode links that is not slow, it is endless: a rebuild spent over two
-- hours in `UPDATE cat_releases` and never committed. All four columns are original, so
-- these belong in the script, not in the ALTER pass.
CREATE INDEX IF NOT EXISTS idx_cat_release_episodes_episode
    ON cat_release_episodes(episode_id, release_id);
CREATE INDEX IF NOT EXISTS idx_cat_review_queue_work
    ON cat_review_queue(work_id, resolved_at);
CREATE INDEX IF NOT EXISTS idx_cat_review_queue_release
    ON cat_review_queue(release_id, resolved_at);
"""


#: The playability ladder, as one expression, so the projector, `link_state`'s
#: incremental sync and the API cannot drift into three different scores.
#: A link we have never verified scores 0 on liveness. A dead or expired link
#: scores 0 outright — the old -450 penalty did not do that job: the bonuses
#: above it stack to +800, so a dead tier-1 stream (500+150+100+50-450 = 350)
#: outranked a live unchecked link that must be resolved (120+100 = 220), and
#: `_ordered_links` sorts by rank_score alone, so the dead copy became the
#: print's best link (backend-loop item 14). A penalty smaller than the bonus
#: stack can never keep a dead link below a live one; only a zero can. An
#: expired link zeroes here too: it 403s like a dead one and is not playable,
#: so it must not outrank a live link either — and the measured scale already
#: scores it 0, so the prior now agrees with the measurement. The inner
#: ELSE -450 survives as a safety net for any out-of-vocabulary state the
#: closed vocabulary (unchecked|active|dead|expired|unknown) does not know.
RANK_SCORE_EXPR = """
    CASE WHEN state IN ('dead', 'expired') THEN 0 ELSE
    (CASE
        WHEN playability IN ('stream', 'both') THEN 500
        WHEN playability = 'download' THEN 250
        WHEN playability = 'resolve_required' THEN 120
        WHEN playability = 'webview' THEN 80
        ELSE 0 END
        + CASE WHEN tier = 1 THEN 150 ELSE 0 END
        + CASE WHEN ephemeral = 0 THEN 100 ELSE 0 END
        + CASE WHEN accepts_ranges = 1 THEN 50 ELSE 0 END
        + CASE WHEN state = 'active' THEN 100
               WHEN state IN ('unknown', 'unchecked') THEN 0
               ELSE -450 END)
    END
"""


# ── Identity ─────────────────────────────────────────────────────────────────

#: The volatile episode-count suffix, mirrored from
#: `fast_fetch._VOLATILE_EPISODE_RES`: a re-scrape rewrites "[S01E08 Added]" as
#: "[S01E09 Added]", and the projection must group both pages into one work.
#: Keep the two in sync — `catalog_v2` must not import the 8,800-line
#: `fast_fetch` for one regex.
_VOLATILE_EPISODE_RES = (
    re.compile(r"\bs\d{1,2}\s*e\d{1,4}\b", re.IGNORECASE),
    re.compile(r"\bs\d{1,2}\s*eps?\b", re.IGNORECASE),
    re.compile(r"\bep(?:isode)?s?\s*\(?\d{1,3}\s*(?:[-–]\s*\d{1,3})?\)?",
               re.IGNORECASE),
    re.compile(r"\bseason\s*\d{1,3}\s*(?:episode|ep)\s*\d{1,4}\b", re.IGNORECASE),
    re.compile(r"\badded\b", re.IGNORECASE),
)


def normalize_title(title: str) -> str:
    text = (title or "").casefold()
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", text)
    for pattern in _VOLATILE_EPISODE_RES:
        text = pattern.sub(" ", text)
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def work_type_for(content_type: str, is_animated: int, title: str = "") -> str:
    ctype = (content_type or "").strip().casefold()
    base = _WORK_TYPE_BY_CONTENT.get(ctype, "unknown")
    if is_animated or ctype == "anime":
        return "anime" if base in ("series", "unknown") else base
    return base


def work_family(work_type: str) -> str:
    """Movies and series never collapse into each other, whatever the title says."""
    return "series" if work_type in _SERIES_TYPES else "movie"


def work_key_for(title: str, year, work_type: str, imdb_id: str = "", tmdb_id=None) -> str:
    if imdb_id:
        return f"imdb:{imdb_id}"
    if tmdb_id not in (None, "", 0):
        return f"tmdb:{tmdb_id}"
    norm = normalize_title(title) or "unknown"
    return f"{work_family(work_type)}:{norm}:{year or 'ny'}"


def fold_journal_remap(conn: sqlite3.Connection) -> dict[str, str]:
    """{merged_work_key: survivor_work_key} from dedup_fold_journal.

    A fold the gate applied must survive the next projection: without
    this, the misfiled post that minted ``movie:my penguin friend:2026``
    re-mints it on the next rebuild and the split returns. The journal
    is the durable record (``_reset`` never wipes it), so the projector
    files any post whose computed key was folded under the survivor
    instead. A print that carries its own external id never reaches a
    merged ``movie:``/``series:`` key (``work_key_for`` prefers the id),
    so a genuine later remake with its own imdb/tmdb id still mints its
    own work; only id-less prints are re-filed, which is exactly the
    population a misfiled year can corrupt.
    """
    if not _has_table(conn, "dedup_fold_journal"):
        return {}
    return {str(row[0]): str(row[1]) for row in conn.execute(
        "SELECT merged_work_key, survivor_work_key FROM dedup_fold_journal")}


# ── Link classification ──────────────────────────────────────────────────────

def classify_link(service: str, source_url: str, final_url: str,
                  playback_type: str, is_temporary: int) -> tuple[str, str]:
    """Returns (kind, playability) from what the URL actually is.

    Only a file or a manifest may be called 'stream'. Everything else keeps its true
    kind (page, bridge, embed) so the API can never promise the player a URL it cannot
    open. `cloud_page` + `resolve_required` means "run the JIT resolver first" — it is
    the honest default for a hoster page, not a failure.
    """
    svc = (service or "").strip().casefold()
    target = final_url or source_url or ""
    lowered = target.lower()

    if not target or lowered.startswith(("magnet:", "torrent:")) or lowered.endswith(".torrent"):
        return ("download_only", "download") if lowered else ("dead_end", "none")
    path = lowered.split("?", 1)[0].split("#", 1)[0]
    last_seg = path.rsplit("/", 1)[-1]
    if any(marker in lowered for marker in _HLS_MARKERS):
        return "hls_manifest", "stream"
    if any(marker in lowered for marker in _DASH_MARKERS):
        return "dash_manifest", "stream"
    if _looks_like_file(lowered):
        if svc in _EMBED_SERVICES:
            # A resolvable embed is still a page the player cannot open
            # directly — the resolver has to run first. A non-resolvable
            # one stays webview: honestly unplayable in the app player.
            return ("embed", "resolve_required" if svc in _SERVER_RESOLVABLE_SERVICES
                    else "webview")
        return ("cdn_direct", "both" if (playback_type or "").lower() == "download" else "stream")
    if path.endswith(_ARCHIVE_MARKERS) or svc in _DOWNLOAD_ONLY_SERVICES:
        return "download_only", "download"
    if svc in _BRIDGE_SERVICES or any(marker in lowered for marker in _BRIDGE_MARKERS):
        return "bridge", "none"
    if (svc in _EMBED_SERVICES or "embed" in svc or "embed" in last_seg
            or path.endswith("/e") or "/e/" in path or _EMBED_HOST_RE.search(lowered)):
        if svc in _SERVER_RESOLVABLE_SERVICES:
            return "embed", "resolve_required"
        return "embed", "webview"
    if (playback_type or "").lower() == "download":
        return "cloud_page", "download"
    if lowered.endswith((".html", ".php", "/drive/")) or "drive" in lowered:
        return "cloud_page", "resolve_required" if is_temporary else "download"
    return "cloud_page", "resolve_required"


# ── Projection ───────────────────────────────────────────────────────────────

def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)
    _migrate_link_state(conn)
    _migrate_evidence_journal(conn)
    _migrate_projection_columns(conn)
    _migrate_work_metadata(conn)
    conn.execute(
        "INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )


def _migrate_projection_columns(conn: sqlite3.Connection) -> None:
    """Add the v2.1 columns to tables built by an older projection.

    `identity_suspect` (per-print review marker) and `display_priority` (§11.2's
    stored ordering) are deliberately NOT indexed inside the DDL script — an index
    over a migrated column breaks every database built before this ALTER existed.
    """
    if _has_table(conn, "cat_releases") and "identity_suspect" not in _columns(conn, "cat_releases"):
        conn.execute("ALTER TABLE cat_releases ADD COLUMN identity_suspect INTEGER NOT NULL DEFAULT 0")
    if _has_table(conn, "cat_entitlements") and "display_priority" not in _columns(conn, "cat_entitlements"):
        conn.execute("ALTER TABLE cat_entitlements ADD COLUMN display_priority"
                     " INTEGER NOT NULL DEFAULT 10")
    # Carry-over fix: director / cast_names (posts carry them; cat_works did
    # not). A projection built before this change gets the columns here.
    if _has_table(conn, "cat_works") and "director" not in _columns(conn, "cat_works"):
        conn.execute("ALTER TABLE cat_works ADD COLUMN director TEXT")
    if _has_table(conn, "cat_works") and "cast_names" not in _columns(conn, "cat_works"):
        conn.execute("ALTER TABLE cat_works ADD COLUMN cast_names TEXT")
    # Auto-grow pipeline (2026-12-07): dub_status, same guarded ALTER
    # pattern as director / cast_names — a no-op when the column already
    # exists, so re-running the migration is safe.
    if _has_table(conn, "cat_works") and "dub_status" not in _columns(conn, "cat_works"):
        conn.execute("ALTER TABLE cat_works ADD COLUMN dub_status TEXT")
    # G3 (2026-12-06): the precomputed safety columns (plan §3.1). Same
    # guarded ALTER pattern as director / cast_names — a no-op when the
    # column already exists, so re-running the migration is safe.
    if _has_table(conn, "cat_works") and "has_flagged_source" not in _columns(conn, "cat_works"):
        conn.execute("ALTER TABLE cat_works ADD COLUMN has_flagged_source"
                     " INTEGER NOT NULL DEFAULT 0")
    if _has_table(conn, "cat_works") and "safety_change_id" not in _columns(conn, "cat_works"):
        conn.execute("ALTER TABLE cat_works ADD COLUMN safety_change_id"
                     " INTEGER NOT NULL DEFAULT 0")
    # The API safety recheck's covering index: a point lookup by work id that
    # answers (is_18_plus, has_flagged_source, safety_change_id) from the
    # index alone, without touching the wide work row. It lives HERE, not in
    # DDL: DDL runs before these ALTERs, so on a database built before the
    # columns existed the CREATE INDEX would fail on a missing column — the
    # same reason `idx_cat_links_ledger` lives in `_migrate_link_state`.
    # Fresh databases reach this line with the columns already in the CREATE
    # TABLE, so they get the index too.
    if (_has_table(conn, "cat_works")
            and {"is_18_plus", "has_flagged_source", "safety_change_id"}
            <= _columns(conn, "cat_works")):
        conn.execute("CREATE INDEX IF NOT EXISTS idx_cat_works_safety"
                     " ON cat_works(id, is_18_plus, has_flagged_source,"
                     " safety_change_id)")
    # Serve gate (2026-12-11): `proven` + its partial index live HERE, not
    # in DDL — DDL runs before these ALTERs, so an index over the column
    # would fail on a database built before it existed (same reason as
    # idx_cat_works_safety above). The partial index holds only proven
    # works, so a gated browse/search seeks the shown set directly.
    if _has_table(conn, "cat_works") and "proven" not in _columns(conn, "cat_works"):
        conn.execute("ALTER TABLE cat_works ADD COLUMN proven"
                     " INTEGER NOT NULL DEFAULT 0")
    if _has_table(conn, "cat_works") and "proven" in _columns(conn, "cat_works"):
        conn.execute("CREATE INDEX IF NOT EXISTS idx_cat_works_proven"
                     " ON cat_works(id) WHERE proven = 1")


#: Multimovies work-metadata scalars (2026-12-10, D3 audit), in the order
#: they appear in the `cat_works` CREATE TABLE. `(name, declaration)` —
#: the declaration is the exact text after the column name in DDL.
WORK_METADATA_SCALARS = (
    ("tmdb_rating", "REAL"),
    ("vote_count", "INTEGER"),
    ("trailer_youtube_id", "TEXT"),
    ("network", "TEXT"),
    ("content_rating", "TEXT"),
    ("writer", "TEXT"),
    ("series_status", "TEXT"),
    ("first_aired", "TEXT"),
)

#: The relation tables `WORK_METADATA_DDL` creates, for the down-migration.
WORK_METADATA_TABLES = (
    "cat_work_cast",
    "cat_franchise",
    "cat_work_franchise",
    "cat_work_recommendation",
)


def _migrate_work_metadata(conn: sqlite3.Connection) -> list:
    """Add the v3 work-metadata columns + relation tables (idempotent).

    Same guarded-ALTER pattern as `_migrate_projection_columns`: SQLite
    has no `ADD COLUMN IF NOT EXISTS`, so each column is added only when
    `PRAGMA table_info` says it is missing — a second run is a no-op and
    returns []. `ALTER TABLE ... ADD COLUMN` on SQLite is metadata-only
    (no table rewrite), so this is cheap even on the 186k-row / 11 GB
    merged catalog; the new columns are all nullable with no default,
    so existing rows keep their values and read NULL for the new fields.
    The relation tables are `CREATE TABLE IF NOT EXISTS`, so they are
    idempotent by construction. Returns the list of columns added.
    """
    added = []
    if _has_table(conn, "cat_works"):
        existing = _columns(conn, "cat_works")
        for name, decl in WORK_METADATA_SCALARS:
            if name not in existing:
                conn.execute(
                    f"ALTER TABLE cat_works ADD COLUMN {name} {decl}")
                added.append(name)
    conn.executescript(WORK_METADATA_DDL)
    return added


def downgrade_work_metadata(conn: sqlite3.Connection) -> list:
    """Reverse `_migrate_work_metadata` (down-migration, destructive).

    Drops the 8 scalar columns and the 4 relation tables, and pins
    `schema_version` back to 2. Data in the dropped columns/tables is
    lost — that is the point of a down-migration — but every other column
    and every row survives untouched. `DROP COLUMN` needs SQLite >= 3.35
    (2021-03); anything older raises sqlite3.OperationalError and the
    caller must upgrade SQLite instead. Run only against a backup-verified
    copy: the apply path is backup first, migrate, verify counts exactly.
    Returns the list of columns dropped.
    """
    dropped = []
    if _has_table(conn, "cat_works"):
        existing = _columns(conn, "cat_works")
        for name, _decl in WORK_METADATA_SCALARS:
            if name in existing:
                conn.execute(f"ALTER TABLE cat_works DROP COLUMN {name}")
                dropped.append(name)
    for table in WORK_METADATA_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    if _has_table(conn, "cat_projection_meta"):
        conn.execute(
            "INSERT OR REPLACE INTO cat_projection_meta (key, value)"
            " VALUES ('schema_version', '2')")
    return dropped


# ── Version groups (§16.2) ───────────────────────────────────────────────────

def _as_rev(value) -> int:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return int(number) if number > 0 else 0


def _read_rev(conn, key: str) -> int:
    if not _has_table(conn, "cat_projection_meta"):
        return 0
    row = conn.execute("SELECT value FROM cat_projection_meta WHERE key = ?", (key,)).fetchone()
    return _as_rev(row[0] if row else None)


def _bump_rev(conn, key: str) -> int:
    """Monotonic +1 on one `cat_projection_meta` revision key."""
    nxt = _read_rev(conn, key) + 1
    conn.execute("INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES (?, ?)",
                 (key, str(nxt)))
    return nxt


def projection_versions(conn) -> dict:
    """The four §16.2 version groups as one dict — all keys always present, `0`
    when the database has never carried one. This is the ETag/`/sync` read
    contract for Layer 2; nothing here mutates the database.

    The health group is stored under the original `health` meta key (advanced by
    `apply_evidence()`) and republished as `health_rev` to match the wire name.
    """
    out = {key: 0 for key in REVISION_KEYS}
    if not _has_table(conn, "cat_projection_meta"):
        return out
    stored = {str(row[0]): row[1] for row in
              conn.execute("SELECT key, value FROM cat_projection_meta")}
    out["catalog_rev"] = _as_rev(stored.get("catalog_rev"))
    out["offsets_rev"] = _as_rev(stored.get("offsets_rev"))
    out["entitlements_rev"] = _as_rev(stored.get("entitlements_rev"))
    out["health_rev"] = _as_rev(stored.get("health_rev") or stored.get(_HEALTH_META_KEY))
    return out


def _migrate_link_state(conn: sqlite3.Connection) -> None:
    """Add the link-state columns to a `cat_links` table built by an older version.

    `CREATE TABLE IF NOT EXISTS` cannot change an existing table, and a v1 projection
    (catalog_full.db) has no `ledger_link_id` and still defaults `state` to 'active'.
    The column is added here; the *default* stays a v1 artifact, because a rebuild
    rewrites every row through `_link_state_of()` anyway — and per the zero-data-loss
    rule we never recreate a 3.2 GB table to fix a default nobody reads."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(cat_links)")}
    if not existing:
        return
    if "ledger_link_id" not in existing:
        conn.execute("ALTER TABLE cat_links ADD COLUMN ledger_link_id INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cat_links_ledger"
                 " ON cat_links(ledger_link_id)")


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (name,)).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set:
    if not _has_table(conn, table):
        return set()
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _migrate_evidence_journal(conn: sqlite3.Connection) -> None:
    """Give ``cat_link_evidence`` the URL each sample was taken against.

    The journal is keyed by ``cat_links.id``, and ``project(reset=True)`` hands
    out fresh ids — so a row written before a rebuild can silently point at a
    different link afterwards. Storing the probed URL makes the association
    re-checkable (and self-healing) without touching the sample itself. Added
    with its own ``ALTER`` statement, deliberately NOT indexed inside the DDL
    script: an index on a migrated column would fail on any database built
    before this column existed. Rows written by older code keep ``url`` NULL and
    are trusted by ``link_id`` alone, exactly as before.
    """
    if not _has_table(conn, "cat_link_evidence"):
        return
    if "url" not in _columns(conn, "cat_link_evidence"):
        conn.execute("ALTER TABLE cat_link_evidence ADD COLUMN url TEXT")


def _reset(conn: sqlite3.Connection) -> None:
    for table in ("cat_works", "cat_work_aliases", "cat_work_sites", "cat_seasons",
                  "cat_episodes", "cat_parts", "cat_releases", "cat_release_episodes",
                  "cat_links", "cat_entitlements", "cat_review_queue"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("DELETE FROM sqlite_sequence WHERE name LIKE 'cat_%'")


def _json_list(value) -> list:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    text = str(value).strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return [text]
    return parsed if isinstance(parsed, list) else [parsed]


def _post_column(post, *names, default=None):
    keys = post.keys()
    for name in names:
        if name in keys and post[name] not in (None, ""):
            return post[name]
    return default


#: Placeholder strings that mean "unknown", never a real value — the same set
#: metadata_backfill.py treats as empty (compared case-insensitively). A
#: director/cast donor that is only a placeholder must not claim the slot.
_PLACEHOLDER_VALUES = {"", "[]", "{}", "n/a", "na", "none", "null", "unknown", "unk"}


def _is_placeholder(value) -> bool:
    return value is None or str(value).strip().lower() in _PLACEHOLDER_VALUES


_DURATION_HMS = re.compile(r"^(\d+):(\d+):(\d+)")
_DURATION_MS = re.compile(r"^(\d+):(\d+)$")
_DURATION_HM = re.compile(r"^(\d+)h\s*(\d+)m", re.IGNORECASE)
_DURATION_H = re.compile(r"^(\d+)h\s*$", re.IGNORECASE)
_DURATION_MIN = re.compile(r"^(\d+)\s*min", re.IGNORECASE)
_DURATION_INT = re.compile(r"^(\d+)$")


def parse_duration_minutes(text):
    """Strict `posts.duration` -> minutes, or None.

    Accepts only the shapes measured on the live catalog (carry-over §2.5):
    ``"NN min"``, ``"Hh Mmin"``, ``"Hh"``, ``"HH:MM:SS"``, ``"MM:SS"``, and a
    bare integer (5–600 = minutes; > 600 = seconds, e.g. ``5400`` = 90 min).
    Requires 5 ≤ minutes ≤ 600. Anything else returns None — never a guess.
    ``HH:MM:SS`` matches a prefix so a trailing ``" hours."`` is tolerated.
    """
    if text is None or isinstance(text, bool):
        return None
    s = str(text).strip()
    if not s:
        return None
    minutes = None
    m = _DURATION_HMS.match(s)
    if m:
        minutes = int(m.group(1)) * 60 + int(m.group(2))
    else:
        m = _DURATION_MS.match(s)
        if m:
            minutes = int(m.group(1))
        else:
            m = _DURATION_HM.match(s)
            if m:
                minutes = int(m.group(1)) * 60 + int(m.group(2))
            else:
                m = _DURATION_H.match(s)
                if m:
                    minutes = int(m.group(1)) * 60
                else:
                    m = _DURATION_MIN.match(s)
                    if m:
                        minutes = int(m.group(1))
                    else:
                        m = _DURATION_INT.match(s)
                        if m:
                            n = int(m.group(1))
                            minutes = round(n / 60) if n > 600 else n
    if minutes is None or minutes < 5 or minutes > 600:
        return None
    return minutes


class _WorkAccumulator:
    """One work across every site page that claims it."""

    __slots__ = ("key", "posts", "best", "aliases", "suspect", "native_year",
                 "remapped_year", "poster_votes")

    def __init__(self, key: str):
        self.key = key
        self.posts: list[sqlite3.Row] = []
        self.best: dict = {}
        self.aliases: set[tuple[str, str, str]] = set()
        self.suspect = 0
        # Year of the first post that keyed here WITHOUT a fold-journal
        # remap (None when every post arrived remapped). The work row's
        # year comes from the head post; a remapped (misfiled-year) post
        # absorbed before any native post must not drag the survivor's
        # year to the misfiled year — see project().
        self.native_year = None
        # Carry-over fallback: year of the first post that arrived via a
        # fold-journal remap. Used only when no native post has a year
        # and the head post has none either (~10 works, carry-over §2.2).
        self.remapped_year = None
        # T5 poster guard: every usable poster this work's pages carry, in
        # first-seen order, so a shared pick can be re-voted from its own
        # pages instead of keeping the first post's stamp.
        self.poster_votes: dict[str, int] = {}

    def best_usable_poster(self, blocked) -> str | None:
        """Most-voted usable poster not in `blocked`, or None.

        A None answer means "no poster", never a fabrication: a work whose
        pages name nothing usable ships without art rather than with
        another work's."""
        counts = {url: votes for url, votes in self.poster_votes.items()
                  if url not in blocked}
        if not counts:
            return None
        ranked = poster_guard.rank_poster_candidates(counts)
        return ranked[0] if ranked else None

    def absorb(self, post: sqlite3.Row) -> None:
        self.posts.append(post)
        # T5 poster guard: a site logo is never a poster. The first post's
        # stamp used to win unconditionally, so one 7StarHD logo file
        # became the "poster" of 4,526 works.
        poster = _post_column(post, "poster_url")
        if poster_guard.is_logo_poster(poster):
            poster = None
        if poster_guard.is_usable_poster(poster):
            self.poster_votes[poster] = self.poster_votes.get(poster, 0) + 1
        pairs = {
            "synopsis": _post_column(post, "synopsis"),
            "genres": _post_column(post, "genres"),
            "imdb_rating": _post_column(post, "imdb_rating"),
            "poster_url": poster,
            "backdrop_urls": _post_column(post, "backdrop_urls"),
            "tmdb_id": _post_column(post, "tmdb_id"),
            "imdb_id": _post_column(post, "imdb_id"),
            "country": _post_column(post, "country"),
            "industry": _post_column(post, "industry"),
            "language": _post_column(post, "language"),
        }
        for field, value in pairs.items():
            if value in (None, ""):
                continue
            if field == "imdb_rating" and title_clean.valid_rating(value) is None:
                # First *valid* rating wins (carry-over §2.4): an invalid
                # rating ("100", "25") must not claim the slot and block a
                # later valid one. The store guard never divides a percent.
                continue
            current = self.best.get(field)
            if current in (None, "") or (
                    field == "imdb_rating"
                    and title_clean.valid_rating(current) is None):
                self.best[field] = value
        # Carry-over: posts.duration is the runtime source (the projector
        # never read it before); director/cast_names are new work columns.
        # First parseable / non-placeholder donor wins, in post-id order.
        if self.best.get("runtime_minutes") in (None, ""):
            minutes = parse_duration_minutes(_post_column(post, "duration"))
            if minutes is not None:
                self.best["runtime_minutes"] = minutes
        for field in ("director", "cast_names"):
            value = _post_column(post, field)
            if value in (None, "") or _is_placeholder(value):
                continue
            if self.best.get(field) in (None, ""):
                self.best[field] = value
        title = _post_column(post, "title")
        site = _post_column(post, "source_site", default="unknown")
        if title:
            self.aliases.add((str(title), site, "aka"))


def _parse_range(text: str) -> tuple[int, int]:
    m = re.search(r"(\d+)\s*-\s*(\d+)", text or "")
    if not m:
        return 0, 0
    lo, hi = int(m.group(1)), int(m.group(2))
    if hi < lo or hi - lo > 500:
        return lo, lo
    return lo, hi


def _hint_int(value) -> int:
    """Scrapers write 'S01', 'Season 2', '1', 'Batch', '' into the same column.

    Take the first integer that appears; anything without one is 0 (unknown),
    never a crash — a dirty page must not abort a whole projection run.
    """
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    m = re.search(r"\d+", str(value))
    return int(m.group()) if m else 0


# ── Facts recoverable from label/page text (§4.2 unpopulated columns) ────────
# Every rule below extracts only what the ledger text literally says; anything a
# label does not name stays NULL. Inventing an air date or an episode count is
# worse than the honest 🛠 marker.

#: Tokens that end an episode-title tail: everything after one of these is
#: presentation metadata, not the episode's name.
_EPISODE_TAIL_STOP_RE = re.compile(
    r"\b(?:\d{3,4}[pi]\b|\d{3,4}p\b|4k|uhd|hd|sd|x[\s.-]*26[45]|h[\s.-]*26[45]|hevc|avc|av1"
    r"|xvid|mpeg ?2|10\s*bit|8\s*bit|hdr ?\d*\+?|dolby ?vision|dovi|esubs?\b|hsubs?\b|subs?\b"
    r"|web[\s.-]?(?:dl|rip)|bluray|bdrip|dvdrip|hd ?tv|telesync|hdtc|telecine|cam(?:rip)?"
    r"|dual|multi[\s-]?audio|audio|hindi|tamil|telugu|english|tollywood|bollywood|hollywood"
    r"|subbed|dubbed|unrated|extended|remastered|restored|director'?s ?cut|imax|uncut"
    r"|complete|batch|pack|full|movie|dvd|ddp?\d*|ac[\s.-]?3|aac|opus|flac|atmos|truehd"
    r"|dts[\s.-]?hd|5\.1|7\.1|2\.0|stereo|mkv|mp4|m4v|avi|ts|fps|ntsc|pal|[vV]\d{1,3})\b|"
    r"\b\d+(?:\.\d+)?\s*(?:gb|mb|tb)\b|\b\d{2,4}[-/.]\d{2}(?:[-/.]\d{2})?\b",
    re.IGNORECASE)
_EPISODE_MARK_RE = re.compile(
    r"\bs\d{1,2}\s*e\d{1,4}\b|\be(?:p(?:isod(?:e)?)?)?\s*\.?\s*\d{1,4}\b(?![\s.-]*(?:\d))",
    re.IGNORECASE)
_AIR_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_RUNTIME_RE = re.compile(r"\b(\d{2,3})\s*(?:min|mins|minutes)\b", re.IGNORECASE)
_SEASON_TITLE_RE = re.compile(
    r"\bseason\s*\d{1,3}\s*[:\-–—]\s*([A-Za-z][A-Za-z0-9' ]{2,60})", re.IGNORECASE)
_SPECIAL_RE = re.compile(r"\bs00\b|\bs0*0\b|(?<![a-z])specials?(?:\s*[:\-]|$)|\bspecials\b",
                         re.IGNORECASE)
_PACK_EP_COUNT_RE = re.compile(r"\b(\d{1,3})\s*(?:eps?\b|episodes?\b|\be\b)", re.IGNORECASE)
_PACK_EP_RANGE_RE = re.compile(
    r"\b(?:ep(?:s(?:odes?)?)?|episode)\s*[\(\[\{]?\s*(\d{1,3})\s*[-–]\s*(\d{1,3})\s*[\)\]\}]?",
    re.IGNORECASE)
_PART_RE = re.compile(r"\b(?:part|chapter|disc|disk)\s*\.?\s*(\d{1,2})\b", re.IGNORECASE)


def _episode_tail_facts(label: str) -> tuple:
    """(episode_title, air_date, runtime_minutes) recovered from one print label.

    Only the text AFTER an SxxExx/E-number marker is considered; it is cut at the
    first presentation token and refused when it still carries digits (a stray
    "1080" is a resolution, not a name). All three return values are NULL when the
    label does not literally name them.
    """
    text = (label or "").replace("_", " ")
    air_m = _AIR_DATE_RE.search(text)
    air_date = air_m.group(0) if air_m else None
    if air_date and not (1 <= int(air_date[5:7]) <= 12 and 1 <= int(air_date[8:10]) <= 31):
        air_date = None
    rt_m = _RUNTIME_RE.search(text)
    runtime = int(rt_m.group(1)) if rt_m and 5 <= int(rt_m.group(1)) <= 600 else None
    title = None
    mark = _EPISODE_MARK_RE.search(text)
    if mark:
        tail = text[mark.end():]
        stop = _EPISODE_TAIL_STOP_RE.search(tail)
        if stop:
            tail = tail[:stop.start()]
        words = tail.strip(" -:.·|,()[]").split()
        if 1 <= len(words) <= 8 and not any(re.search(r"\d", w) for w in words) \
                and any(c.isalpha() for c in "".join(words)):
            title = " ".join(words)[:80] or None
    return title, air_date, runtime


def _season_title_from_label(label: str) -> str | None:
    """`Season 2: Exams` → 'Exams'; a label that only numbers the season stays NULL."""
    m = _SEASON_TITLE_RE.search(label or "")
    if not m:
        return None
    words = m.group(1).strip(" -:.·|,").split()
    stop = _EPISODE_TAIL_STOP_RE.search(" ".join(words))
    if stop:
        words = words[:len(" ".join(words)[:stop.start()].split())]
    text = " ".join(words).strip(" -:.·|,")
    return text[:80] or None


def _looks_special(season_text: str, label: str) -> bool:
    """S00 / 'Specials' naming in the season column or the label — specials are a
    real season type the ledger carries, not an unresolved season number."""
    blob = f"{season_text or ''} {label or ''}"
    return bool(_SPECIAL_RE.search(blob))


def _pack_span(label: str) -> tuple[int, int] | None:
    """(lo, hi) an explicit `EP(01-12)` range or `12EP`/`12 Episodes` count names on
    a pack label; None when the label says nothing about how many episodes it holds.
    """
    text = label or ""
    m = _PACK_EP_RANGE_RE.search(text)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        if 1 <= lo <= hi and hi - lo + 1 <= MAX_ENUMERATED_EPISODES:
            return lo, hi
    m = _PACK_EP_COUNT_RE.search(text)
    if m:
        count = int(m.group(1))
        if 1 <= count <= MAX_ENUMERATED_EPISODES:
            return 1, count
    return None


def _part_number(label: str) -> int:
    """Digit a `Part n` / `Chapter n` / `Disc n` marker names, or 0."""
    m = _PART_RE.search(label or "")
    return int(m.group(1)) if m else 0


def _release_coverage(desc: dict, season_hint, work_family: str) -> tuple[str, int, int]:
    """(coverage_type, season_number, episode_count_covered) for one print."""
    scope = desc.get("scope") or "unknown"
    season = int(desc.get("season") or 0) or _hint_int(season_hint)
    episode = int(desc.get("episode") or 0)
    lo, hi = _parse_range(desc.get("episode_range") or "")

    if work_family == "movie" and not episode and not season:
        return "whole_work", 0, 0
    if episode and not lo:
        return "single_episode", season, 1
    if lo and hi > lo:
        return "episode_range", season, hi - lo + 1
    if desc.get("is_pack") or scope in ("season_pack", "miniseries", "multi_season"):
        return "season_pack", season, 0
    if scope == "episode":
        return "single_episode", season, episode or 1
    if season and not episode:
        return "season_pack", season, 0
    return "whole_work", season, 0


def _guard_shared_posters(works: dict[str, _WorkAccumulator]) -> dict:
    """Re-pick the poster of any work whose pick is shared by many works.

    T5 poster guard (FLAG 2): a poster URL stamped onto many works is a bad
    import, not art — measured 2026-11-29, one Masterplan backdrop on 8,558
    works, a second backdrop on 6,673, a site logo on 4,526. The shared set
    is counted over this run's own picks, so a rebuild can never re-stamp
    the same URL onto thousands of works: each flagged work re-votes from
    its own pages, or ships with no poster. Returns exact counts."""
    picks = [acc.best.get("poster_url") for acc in works.values()]
    blocked = poster_guard.shared_urls(
        [pick for pick in picks if pick],
        threshold=poster_guard.SHARED_POSTER_THRESHOLD)
    reattached = 0
    cleared = 0
    for acc in works.values():
        pick = acc.best.get("poster_url")
        if pick and (pick in blocked or poster_guard.is_logo_poster(pick)):
            replacement = acc.best_usable_poster(blocked)
            acc.best["poster_url"] = replacement
            if replacement is None:
                cleared += 1
            else:
                reattached += 1
    if blocked:
        _progress(f"poster guard: {len(blocked)} shared poster(s) blocked, "
                  f"{reattached} works re-attached, {cleared} cleared to no poster")
    return {"blocked": len(blocked), "blocked_urls": blocked,
            "reattached": reattached, "cleared": cleared}


def _has_flagged_source(posts) -> int:
    """1 when any post folded into the work is a flagged source (G3, §3.1).

    Reuses exactly the two legs the G1.1 `adult_denylist` derivation and the
    merge adult fold already use — no new flagging rule is invented here:

    * the denylist EXISTS leg (`adult_denylist.EXPOSED_WORKS_SQL`): a folded
      post with `is_18_plus = 1`. The merge fold
      (`merge_catalogs.reconcile_adult_on_merge`, via
      `fast_fetch.corroborated_adult_exposures`) is what stamps that flag on
      a twin row, so a post flagged by the fold counts here exactly as a
      post flagged at ingest does;
    * the adult-only-domain leg (`fast_fetch.site_implies_adult`, i.e.
      `ADULT_SOURCE_SITES` = xprimehub / missav / javmost — hosts whose whole
      catalog is adult): a post from one of those hosts. The save choke point
      (`fast_fetch.save_scraped_data` → `is_adult_title(..., source_site=...)`)
      stamps `is_18_plus = 1` on those rows already, so this leg is a
      backstop for rows that reached the ledger by another path. The
      `domains_config.adult_only` / `domain_registry.is_adult_only`
      construct is Phase 2 (§2.1) and does not exist yet — the G1.1
      denylist doc says the same — so there is nothing else to consult.

    The import is local on purpose: `catalog_v2` stays import-light (the
    existing `import release_descriptor` inside `project()` does the same),
    and `fast_fetch` never imports `catalog_v2`, so there is no cycle.
    """
    from fast_fetch import site_implies_adult

    for post in posts:
        if int(_post_column(post, "is_18_plus", default=0) or 0):
            return 1
        if site_implies_adult(_post_column(post, "source_site", default="")):
            return 1
    return 0


def _prior_safety(conn: sqlite3.Connection) -> dict:
    """Stored (has_flagged_source, safety_change_id, is_18_plus) per work_key.

    Read BEFORE `_reset` wipes `cat_works`, so a full-rebuild re-projection
    can keep a work's `safety_change_id` when its safety state is unchanged
    instead of minting a fresh one. Empty when the table (or the columns)
    does not exist yet — a first-ever projection. `reset=False` reads the
    same snapshot: the table is not wiped there, so the values are live.
    """
    if not _has_table(conn, "cat_works"):
        return {}
    cols = _columns(conn, "cat_works")
    if not {"has_flagged_source", "safety_change_id", "is_18_plus"} <= cols:
        return {}
    return {
        str(row[0]): (int(row[1] or 0), int(row[2] or 0), int(row[3] or 0))
        for row in conn.execute(
            "SELECT work_key, has_flagged_source, safety_change_id, is_18_plus"
            " FROM cat_works")
    }


def _safety_change_id(prior: tuple | None, *, is_18_plus: int,
                      has_flagged_source: int) -> int:
    """The `safety_change_id` to store for one work.

    The safety state is the pair (`is_18_plus`, `has_flagged_source`) — the
    two inputs of the public-visibility verdict the API recheck reads, so
    any change to either must invalidate a cached verdict. A newly
    projected work starts at 1. An unchanged state keeps its stored id; a
    changed state bumps it by exactly 1. `prior` is None for a work the
    previous projection never held. A stored id of 0 means "never
    evaluated" — the ALTER DEFAULT a migration stamps on pre-existing rows
    — so the first projection that evaluates such a work stamps 1 whether
    or not the state differs from the (unevaluated) stored row.
    """
    if prior is None:
        return 1
    prior_flagged, prior_id, prior_adult = prior
    if prior_id == 0:
        return 1
    if prior_flagged == has_flagged_source and prior_adult == is_18_plus:
        return prior_id
    return prior_id + 1


def project(conn: sqlite3.Connection, *, rev: int | None = None, reset: bool = True,
             verbose: bool = True) -> dict:
    """Rebuild the canonical catalog from the ingest ledger in `conn`.

    Idempotent: the same ledger produces the same rows. Returns counters so a caller
    (and the tests) can prove nothing was dropped.
    """
    import release_descriptor

    started = time.time()
    ensure_schema(conn)
    # A rebuild re-allocates every cat_* id; snapshot the stable keys first so the
    # churn can be recorded in cat_id_map afterwards (§3 id stability).
    before = _stable_id_lists(conn) if reset else None
    # G3: snapshot the stored safety state before `_reset` wipes `cat_works`,
    # so a rebuild keeps a work's `safety_change_id` when its safety state is
    # unchanged (see `_prior_safety`). Read in both modes: `reset=False`
    # keeps the table, so the snapshot is the live state there.
    prior_safety = _prior_safety(conn)
    catalog_rev = _bump_rev(conn, "catalog_rev")
    if reset:
        _reset(conn)

    ledger = conn.execute(
        """
        SELECT p.id AS post_id, p.*
        FROM posts p
        ORDER BY p.id
        """
    )
    works: dict[str, _WorkAccumulator] = {}
    now = time.time()
    post_count = 0
    # DB-08: high-water post id, stamped into cat_projection_meta below so the
    # gap auditor can tell exactly which posts a later run has never seen.
    max_post_id = 0
    # Fold-journal remap (T3): a post whose computed key was folded away
    # is filed under the survivor instead, so the next rebuild cannot
    # re-split a folded work. Loaded once — the journal survives _reset.
    remap = fold_journal_remap(conn)
    for row in ledger:
        post_count += 1
        max_post_id = max(max_post_id, int(row["post_id"]))
        clean_title = _post_column(row, "clean_title", default="") or _post_column(
            row, "title", default="") or "Unknown"
        year = _post_column(row, "year")
        wtype = work_type_for(
            _post_column(row, "content_type", default="movie"),
            int(_post_column(row, "is_animated", default=0) or 0),
            clean_title,
        )
        key = work_key_for(
            clean_title, year, wtype,
            _post_column(row, "imdb_id", default=""), _post_column(row, "tmdb_id"),
        )
        remapped_key = remap.get(key)
        if remapped_key is not None:
            key = remapped_key
        acc = works.setdefault(key, _WorkAccumulator(key))
        if remapped_key is None and acc.native_year is None and year is not None:
            acc.native_year = year
        if remapped_key is not None and acc.remapped_year is None and year is not None:
            acc.remapped_year = year
        acc.absorb(row)

    _progress(f"ledger read: {post_count} posts -> {len(works)} works "
              f"({time.time() - started:.0f}s)")
    poster_guard_result = _guard_shared_posters(works)
    blocked_posters = poster_guard_result["blocked_urls"]
    # Incremental re-projection: the stored poster per work, so a stored
    # shared/logo poster (stamped before the guard existed) can be
    # replaced by this run's guarded pick instead of surviving forever
    # under the fill-only-empty COALESCE (2026-12-11). A stored poster
    # that is neither shared nor a logo still wins — fill-only-empty is
    # unchanged for honest art.
    prior_posters = {}
    if not reset:
        try:
            prior_posters = {row[0]: row[1] for row in conn.execute(
                "SELECT work_key, poster_url FROM cat_works")}
        except Exception:  # noqa: BLE001 — no prior table, no prior posters
            prior_posters = {}

    work_ids: dict[str, int] = {}
    adult_keys: set[str] = set()
    flagged_keys: set[str] = set()
    for key, acc in works.items():
        head = acc.posts[0]
        title = _post_column(head, "clean_title", default="") or _post_column(head, "title", "Unknown")
        # Rolled up over every page in the work, exactly like `is_18_plus`: the head
        # post is the richest record, not a statement about the medium, and a show
        # carried by an anime-only page alongside a general one is animation either
        # way. Reading the head alone made both the `anime` work type and the Anime
        # facet depend on which site won the merge.
        is_animated = 1 if any(int(_post_column(p, "is_animated", default=0) or 0)
                               for p in acc.posts) else 0
        wtype = work_type_for(
            _post_column(head, "content_type", default="movie"),
            is_animated,
            title,
        )
        # A remapped accumulator's head may be a misfiled-year post: the
        # work row keeps the year of its first native (un-remapped) post
        # instead. When nothing was remapped native_year IS the head's
        # year, so this changes nothing for ordinary works; when every
        # post arrived remapped (the survivor's own posts left the
        # ledger) it falls back to the first remapped post's year, then
        # the head's year, and the year_conflict review still flags the row.
        year = (acc.native_year if acc.native_year is not None
                else (acc.remapped_year if acc.remapped_year is not None
                      else _post_column(head, "year")))
        # One roll-up over the work's pages decides three things at once: the column,
        # whether this work may be counted in a public aggregate, and how many of its
        # prints/links are public. `/api/v1/stats` read the unfiltered totals from the
        # projection — measured 2026-10-29 it answered `posts=116922` out of a catalog
        # holding 146,176 ledger posts and 14,617 `is_18_plus=1` rows — and advertised
        # works it will never display. The answer has to be stamped here, where the
        # flag is already known, because a per-request join over 3.4M `cat_links` rows
        # is not something this one-core box serves.
        adult = any(int(_post_column(p, "is_18_plus", default=0) or 0) for p in acc.posts)
        if adult:
            adult_keys.add(key)
        # G3: the precomputed safety fact for this work — the G1.1 denylist
        # derivation, evaluated over the same folded posts `adult` reads.
        # `has_flagged_source` can exceed `is_18_plus`: a post from an
        # adult-only-domain host flags here even when its stored post flag
        # is 0 — the denylist's exposed works are exactly that shape, and
        # the API recheck must see them without joining the ledger.
        flagged = _has_flagged_source(acc.posts)
        if flagged:
            flagged_keys.add(key)
        safety_id = _safety_change_id(
            prior_safety.get(key), is_18_plus=1 if adult else 0,
            has_flagged_source=flagged)
        # A4-F6: the work rating is the store guard, not a bare float() —
        # a percent or vote count filed on a post (``"100"`` on Kesariya@100,
        # ``25`` on Dupahiya) used to mint a fake ★ 10.0 / ★ 2.5 work
        # rating here. title_clean.valid_rating rejects anything outside
        # 0–10 instead of dividing it into a plausible-looking score.
        rating = title_clean.valid_rating(acc.best.get("imdb_rating"))
        # reset=False (incremental re-projection) upserts: the work_key UNIQUE
        # constraint used to crash the second run here. Every ledger-derived
        # column refreshes on conflict; first_seen_at only ever moves earlier.
        # The _finalize()-derived columns (release_count, best_quality_score,
        # available_stream, ...) are recomputed below, so they are not in the
        # update set. reset=True is unchanged: the table is empty, so every
        # row takes the plain-insert path and the update clause never fires.
        # Carry-over: metadata columns are fill-only-empty (COALESCE) on
        # conflict — a re-projection that recomputes a field as NULL (its
        # donor post lost the value, or left the work) must not wipe the
        # stored value. Identity/rollup columns (title, work_type,
        # is_18_plus, has_flagged_source, safety_change_id, site_count, ...)
        # stay unconditional: they are recomputed from the full current
        # ledger and are never "missing" in a way that loses data.
        # Trade-off, stated plainly: a work
        # keeps its first-ever metadata value and never upgrades it; a
        # "best donor wins" upgrade is a separate, later enhancement.
        stored_poster = prior_posters.get(key)
        if stored_poster and stored_poster not in blocked_posters \
                and not poster_guard.is_logo_poster(stored_poster):
            final_poster = stored_poster
        else:
            final_poster = acc.best.get("poster_url")
        cur = conn.execute(
            """
            INSERT INTO cat_works (work_key, title, original_title, year, work_type,
                is_animated, is_18_plus, has_flagged_source, safety_change_id,
                synopsis, genres, languages, country, industry,
                imdb_rating, imdb_id, tmdb_id, poster_url, backdrop_urls,
                runtime_minutes, director, cast_names, site_count,
                entitlement_model, first_seen_at, updated_at, source_rev)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'free', ?, ?, ?)
            ON CONFLICT(work_key) DO UPDATE SET
                title = excluded.title,
                original_title = excluded.original_title,
                year = COALESCE(cat_works.year, excluded.year),
                work_type = excluded.work_type,
                is_animated = excluded.is_animated,
                is_18_plus = excluded.is_18_plus,
                has_flagged_source = excluded.has_flagged_source,
                safety_change_id = excluded.safety_change_id,
                synopsis = COALESCE(NULLIF(cat_works.synopsis, ''), excluded.synopsis),
                genres = COALESCE(NULLIF(cat_works.genres, ''), excluded.genres),
                languages = COALESCE(NULLIF(cat_works.languages, ''), excluded.languages),
                country = COALESCE(NULLIF(cat_works.country, ''), excluded.country),
                industry = COALESCE(NULLIF(cat_works.industry, ''), excluded.industry),
                imdb_rating = COALESCE(cat_works.imdb_rating, excluded.imdb_rating),
                imdb_id = COALESCE(NULLIF(cat_works.imdb_id, ''), excluded.imdb_id),
                tmdb_id = COALESCE(NULLIF(cat_works.tmdb_id, ''), excluded.tmdb_id),
                poster_url = excluded.poster_url,
                backdrop_urls = COALESCE(NULLIF(cat_works.backdrop_urls, ''), excluded.backdrop_urls),
                runtime_minutes = COALESCE(cat_works.runtime_minutes, excluded.runtime_minutes),
                director = COALESCE(NULLIF(cat_works.director, ''), excluded.director),
                cast_names = COALESCE(NULLIF(cat_works.cast_names, ''), excluded.cast_names),
                site_count = excluded.site_count,
                entitlement_model = excluded.entitlement_model,
                first_seen_at = MIN(cat_works.first_seen_at, excluded.first_seen_at),
                updated_at = excluded.updated_at,
                source_rev = excluded.source_rev
            RETURNING id
            """,
            (
                key, title, _post_column(head, "title", default=title), year, wtype,
                is_animated,
                1 if adult else 0,
                flagged, safety_id,
                acc.best.get("synopsis"), acc.best.get("genres"),
                _post_column(head, "language", default=""),
                # Dev-cleanup (2026-11-18): no "Unknown" defaults — the
                # projection minted the literal word on works whose head
                # post had no country/industry (89,029 / 89,537 works).
                # A missing value is NULL; the API nulls placeholders
                # at serve time too.
                _post_column(head, "country", default=None),
                _post_column(head, "industry", default=None), rating,
                acc.best.get("imdb_id"), acc.best.get("tmdb_id"),
                final_poster, acc.best.get("backdrop_urls"),
                acc.best.get("runtime_minutes"), acc.best.get("director"),
                acc.best.get("cast_names"),
                len({str(_post_column(p, "source_site", default="unknown")) for p in acc.posts}),
                min((p["created_at"] for p in acc.posts if p["created_at"]), default=now),
                now, rev or 0,
            ),
        )
        work_id = cur.fetchone()[0]
        work_ids[key] = work_id
        for alias, site, kind in acc.aliases:
            conn.execute(
                "INSERT OR IGNORE INTO cat_work_aliases (work_id, alias, locale, source_site, kind)"
                " VALUES (?, ?, NULL, ?, ?)",
                (work_id, alias, site, kind),
            )

    conn.commit()
    _progress(f"works written: {len(work_ids)} ({time.time() - started:.0f}s)")
    counters = _project_pages(conn, works, work_ids, release_descriptor, now, adult_keys,
                              catalog_rev=catalog_rev, reset=reset)
    _progress(f"pages/prints done: {counters['releases']} prints, {counters['links']} links "
              f"({time.time() - started:.0f}s)")
    # Prune stale ledger_release map rows: a ledger release deleted from
    # `releases` after an earlier rev leaves its cat_id_map row behind
    # (append-only, never in _reset), so the translator keeps resolving
    # it to a wrong print (1-8: 22928 -> 47703 Arthur Christmas).
    counters["ledger_release_pruned"] = _prune_stale_ledger_release_map(conn)
    _progress(f"ledger_release map pruned: {counters['ledger_release_pruned']} stale row(s) "
              f"({time.time() - started:.0f}s)")
    _finalize(conn, works, work_ids, now, counters)
    _progress(f"finalized ({time.time() - started:.0f}s)")

    mapped = _record_id_map(conn, before, catalog_rev) if before else 0
    safe = safe_link_rollup(conn) or {}
    summary = {
        "works": len(work_ids),
        "releases": counters["releases"],
        "links": counters["links"],
        # The same numbers with every `is_18_plus` work removed, plus the verified
        # share of the public links. `/api/v1/stats` reads these instead of counting
        # `cat_*` rows per request: the public surface must not advertise a catalog
        # scale that includes titles it will never display, and it must not call a
        # link it has never knocked on live.
        "works_safe": len(work_ids) - len(adult_keys),
        "adult_works": len(adult_keys),
        # G3: works carrying a flagged source (the precomputed column's
        # population, so ops can see the denylist-derivation size without
        # re-deriving it). `>= adult_works`: the site leg can flag a work
        # whose posts are all unflagged.
        "flagged_source_works": len(flagged_keys),
        "releases_safe": counters["releases_safe"],
        "links_safe": safe.get("links_safe", 0),
        "links_active_safe": safe.get("links_active_safe", 0),
        "links_resumable_safe": safe.get("links_resumable_safe", 0),
        "links_temporary_safe": safe.get("links_temporary_safe", 0),
        "episodes": counters["episodes"],
        "seasons": counters["seasons"],
        "parts": counters["parts"],
        "posts": post_count,
        "identity_suspect": counters["suspect"],
        "release_dups": counters["release_dups"],
        "ledger_release_mapped": counters["ledger_release_mapped"],
        "ledger_release_pruned": counters["ledger_release_pruned"],
        "stale_prints_pruned": counters["stale_prints_pruned"],
        "episodes_pruned": counters["episodes_pruned"],
        "pack_phantom_links_pruned": counters["pack_phantom_links_pruned"],
        "unattributed_links": counters["unattributed"],
        "catalog_rev": catalog_rev,
        "seconds": round(time.time() - started, 2),
    }
    summary["id_mapped"] = mapped
    conn.execute("INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('id_map_rows', ?)",
                 (str(mapped),))
    for key, value in summary.items():
        conn.execute("INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES (?, ?)",
                     (key, str(value)))
    conn.execute("INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('projected_at', ?)",
                 (str(now),))
    # DB-08: high-water post id at projection time (see projection_gap()).
    conn.execute("INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('posts_max_id', ?)",
                 (str(max_post_id),))
    # How much of the projected catalog has actually been knocked on. Recorded every
    # rebuild so ops can see the honest coverage number in the same table that says
    # when the projection was made — a 100%-active catalog with coverage 0.0 is the
    # defect this exists to expose (HANDOFF_audit.md D7).
    by_state = {str(row[0]): int(row[1]) for row in
                conn.execute("SELECT state, COUNT(*) FROM cat_links GROUP BY state")}
    conn.execute(
        "INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('links_by_state', ?)",
        (json.dumps(by_state, sort_keys=True),))
    conn.execute(
        "INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('link_coverage', ?)",
        (str(round(by_state.get("active", 0) / sum(by_state.values()), 4)
             if by_state else 0.0),))
    summary["links_by_state"] = by_state
    # The same breakdown with every 18+ work removed. `/api/v1/stats` publishes it, and
    # a public surface may not answer "3.4M links, 34k of them dead" out of a number
    # that silently includes what it will never show.
    safe_by_state = safe.get("links_by_state_safe") or {}
    conn.execute(
        "INSERT OR REPLACE INTO cat_projection_meta (key, value)"
        " VALUES ('links_by_state_safe', ?)",
        (json.dumps(safe_by_state, sort_keys=True),))
    summary["links_by_state_safe"] = safe_by_state
    conn.commit()
    if verbose:
        print(f"[✓] catalog v2 projected: {summary}", flush=True)
    return summary


def projection_gap(conn: sqlite3.Connection) -> dict:
    """Read-only census of the posts→works projection gap (DB-08).

    ``posts - works`` is NOT a defect count on its own: most of it is
    legitimate folding (several posts — one per site — share one work key).
    This splits the arithmetic gap into its two real parts:

    * ``posts_since_projection`` — posts the last ``project()`` run never
      saw (id above the stamped ``posts_max_id`` watermark, or
      ``created_at`` past ``projected_at`` on pre-DB-08 projections);
    * ``new_works`` — how many of those posts would mint a NEW work on a
      re-projection (keys computed with the same ``work_key_for`` the
      projector uses), vs ``folding_posts`` that collapse into a work that
      already exists.

    Never writes. On the live catalog of 2026-11-24 this answers
    posts_since_projection=1508, new_works=1503, folding_posts=5, against
    an arithmetic gap of 34,891 — i.e. the gap is folding + staleness, and
    the projector itself drops nothing.
    """
    meta = {row[0]: row[1]
            for row in conn.execute("SELECT key, value FROM cat_projection_meta")}
    projected_at = float(meta.get("projected_at") or 0)
    posts = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    works = conn.execute("SELECT COUNT(*) FROM cat_works").fetchone()[0]
    work_keys = {row[0] for row in conn.execute("SELECT work_key FROM cat_works")}
    watermark = meta.get("posts_max_id")
    cols = ("id, clean_title, title, year, content_type, is_animated,"
            " imdb_id, tmdb_id")
    if watermark is not None:
        new_rows = conn.execute(
            f"SELECT {cols} FROM posts WHERE id > ? ORDER BY id",
            (int(watermark),)).fetchall()
    else:
        # Pre-DB-08 projection: no watermark — fall back to the wall-clock
        # stamp. created_at is written by SQLite CURRENT_TIMESTAMP (UTC), so
        # the epoch converts with gmtime, not localtime.
        stamp = (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(projected_at))
                 if projected_at else "0000-00-00 00:00:00")
        new_rows = conn.execute(
            f"SELECT {cols} FROM posts WHERE created_at > ? ORDER BY id",
            (stamp,)).fetchall()
    new_keys: dict[str, int] = {}
    remap = fold_journal_remap(conn)
    for row in new_rows:
        clean_title = row[1] or row[2] or "Unknown"
        wtype = work_type_for(
            row[4] or "movie", int(row[5] or 0), clean_title)
        key = work_key_for(clean_title, row[3], wtype, row[6] or "", row[7])
        # A post the journal already folded is not a new work: it folds
        # into the survivor on the next projection (see project()).
        key = remap.get(key, key)
        new_keys[key] = new_keys.get(key, 0) + 1
    new_works = sum(1 for key in new_keys if key not in work_keys)
    folding = sum(count for key, count in new_keys.items() if key in work_keys)
    return {
        "posts": posts,
        "works": works,
        "gap_posts_minus_works": posts - works,
        "projected_at": projected_at,
        "posts_max_id": int(watermark) if watermark is not None else None,
        "posts_since_projection": len(new_rows),
        "new_works": new_works,
        "folding_posts": folding,
    }


def _materialise_covered_episodes(conn, counters, episode_index, *, work_id,
                                  season_number, season_type, coverage, desc,
                                  ep_count, release_id, label) -> None:
    """Mint/link the concrete episodes one print covers.

    Shared by the fresh-print path and the cross-run reconciliation path
    (a reused print whose derived coverage changed): both must leave the
    same `cat_episodes` + `cat_release_episodes` shape for the same
    ledger row, or a parser fix would heal new prints and strand old
    ones with their phantom links."""
    season_id = _season_id(conn, work_id, season_number, counters,
                           season_type=season_type)
    ep_facts = (_episode_tail_facts(str(label or ""))
                if coverage == "single_episode" else (None, None, None))
    for ep_number in _covered_episodes(desc, coverage, ep_count):
        ekey = (work_id, season_number, ep_number)
        episode_id = episode_index.get(ekey)
        if episode_id is None:
            # ON CONFLICT DO NOTHING + RETURNING tells an insert apart
            # from a reuse: a cross-run episode already exists (the
            # UNIQUE(season_id, number) row from the earlier run), so the
            # insert is skipped and the existing id is read back instead
            # of crashing.
            ecur = conn.execute(
                "INSERT INTO cat_episodes (work_id, season_id, number,"
                " title, air_date, runtime_minutes) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(season_id, number) DO NOTHING RETURNING id",
                (work_id, season_id, ep_number) + ep_facts,
            )
            inserted = ecur.fetchone()
            if inserted is not None:
                episode_id = inserted[0]
                counters["episodes"] += 1
            else:
                episode_id = conn.execute(
                    "SELECT id FROM cat_episodes WHERE season_id = ? AND number = ?",
                    (season_id, ep_number),
                ).fetchone()[0]
                if any(ep_facts):
                    conn.execute(
                        "UPDATE cat_episodes SET title = COALESCE(title, ?),"
                        " air_date = COALESCE(air_date, ?),"
                        " runtime_minutes = COALESCE(runtime_minutes, ?) WHERE id = ?",
                        ep_facts + (episode_id,),
                    )
            episode_index[ekey] = episode_id
        elif any(ep_facts):
            conn.execute(
                "UPDATE cat_episodes SET title = COALESCE(title, ?),"
                " air_date = COALESCE(air_date, ?),"
                " runtime_minutes = COALESCE(runtime_minutes, ?) WHERE id = ?",
                ep_facts + (episode_id,),
            )
        conn.execute(
            "INSERT OR IGNORE INTO cat_release_episodes"
            " (release_id, episode_id, ordinal) VALUES (?, ?, ?)",
            (release_id, episode_id, ep_number),
        )


def _project_pages(conn, works, work_ids, release_descriptor, now,
                   adult_keys: frozenset[str] | set[str] = frozenset(),
                   catalog_rev: int | None = None, reset: bool = True) -> dict:
    counters = {"releases": 0, "links": 0, "episodes": 0, "seasons": 0, "suspect": 0,
                "unattributed": 0, "release_dups": 0, "parts": 0,
                "stale_prints_pruned": 0, "episodes_pruned": 0,
                "pack_phantom_links_pruned": 0,
                # Session 107: ledger->cat release pairs written to
                # cat_id_map (kind 'ledger_release') in this pass, so the
                # play path can translate a legacy `releases.id`.
                "ledger_release_mapped": 0,
                # The adult-excluded mirror of `releases`, accumulated in the same pass
                # so a public aggregate never has to re-derive it with a join. The link
                # family is NOT mirrored here: those numbers come from
                # `safe_link_rollup()`, off the rows that survived `INSERT OR IGNORE`.
                "releases_safe": 0}
    episode_index: dict[tuple[int, int, int], int] = {}
    # (work_id, natural print key) -> release_id, so the same print mirrored by a
    # scraper that re-emitted a page collapses onto one row instead of two siblings.
    print_index: dict[tuple[int, tuple], int] = {}
    # Cross-run reconciliation (2026-12-11): coverage/season/episode_range
    # are DERIVED from the label, so when the derivation changes (the
    # resolution-as-range parser guard: "Episode 01 - 1080p" minted
    # "1-108", now single_episode) the seeded print's stored key no longer
    # matches the fresh key and a duplicate print was minted while the
    # phantom range print — and its 108 episode links — lived forever
    # (Peaky Blinders: 108 episodes per season live). The identity index
    # keys a seeded print WITHOUT the derived fields, so the same ledger
    # row reclaims its print and the derived fields refresh in place.
    seeded_identity: dict[tuple, list[int]] = {}
    seeded_rows: dict[int, dict] = {}
    claimed_seeded: set[int] = set()

    seen = 0
    for key, acc in works.items():
        seen += 1
        if PROGRESS_EVERY and seen % PROGRESS_EVERY == 0:
            _progress(f"projects {seen}/{len(works)} works: {counters['releases']} prints, "
                      f"{counters['links']} links")
        work_id = work_ids[key]
        displayable = key not in adult_keys
        # reset=False: the prints this work already owns survive in the table,
        # so seed the in-run dedupe index from them (one indexed lookup per
        # work on idx_cat_releases_work). Without this, a re-projection would
        # mint a duplicate row per print — cat_releases has no UNIQUE key to
        # catch it. The seed key is built exactly like `pkey` below, including
        # the stored NULL→0 season_number mapping; describe() always returns
        # "unknown" (never None/"") for resolution/source_tag/codec, so the
        # stored values match the fresh key components exactly.
        seeded_ids: set[int] = set()
        if not reset:
            for row in conn.execute(
                    "SELECT id, label, source_site, origin_url, coverage_type,"
                    " season_number, resolution, source_tag, codec, size_bytes,"
                    " episode_range FROM cat_releases WHERE work_id = ?",
                    (work_id,)):
                skey = (
                    work_id, str(row["label"] or "").strip().casefold(),
                    str(row["source_site"] or ""), str(row["origin_url"] or ""),
                    str(row["coverage_type"] or ""),
                    int(row["season_number"]) if row["season_number"] is not None else 0,
                    str(row["resolution"] or ""), str(row["source_tag"] or ""),
                    str(row["codec"] or ""), int(row["size_bytes"] or 0),
                    str(row["episode_range"] or ""),
                )
                print_index[skey] = int(row["id"])
                seeded_ids.add(int(row["id"]))
                ikey = (work_id, str(row["label"] or "").strip().casefold(),
                        str(row["source_site"] or ""),
                        str(row["origin_url"] or ""),
                        str(row["resolution"] or ""),
                        str(row["source_tag"] or ""),
                        str(row["codec"] or ""),
                        int(row["size_bytes"] or 0))
                seeded_identity.setdefault(ikey, []).append(int(row["id"]))
                seeded_rows[int(row["id"])] = {
                    "label": str(row["label"] or ""),
                    "episode_range": str(row["episode_range"] or ""),
                }
        family = work_family(str(conn.execute(
            "SELECT work_type FROM cat_works WHERE id = ?", (work_id,)).fetchone()[0]))
        pages = {}
        for page in acc.posts:
            if page["url"]:
                pages[str(page["url"])] = (
                    _post_column(page, "source_site", default="unknown"), int(page["post_id"]),
                    _post_column(page, "title", default=""), _post_column(page, "content_type"))
        for post_id in {int(p["post_id"]) for p in acc.posts}:
            for extra in conn.execute(
                "SELECT source_site, url, source_title FROM post_sources WHERE post_id = ?",
                (post_id,)).fetchall():
                if extra["url"] and str(extra["url"]) not in pages:
                    pages[str(extra["url"])] = (
                        extra["source_site"] or "unknown", post_id, extra["source_title"] or "", None)
        for page_url, (page_site, page_post, page_title, page_ctype) in sorted(pages.items()):
            # reset=False refreshes last_seen_at (and the page fields) instead
            # of keeping the first run's row forever via INSERT OR IGNORE.
            conn.execute(
                """
                INSERT INTO cat_work_sites
                    (work_id, source_site, post_id, page_url, page_title, page_content_type, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(work_id, page_url) DO UPDATE SET
                    source_site = excluded.source_site,
                    post_id = excluded.post_id,
                    page_title = excluded.page_title,
                    page_content_type = excluded.page_content_type,
                    last_seen_at = excluded.last_seen_at
                """,
                (work_id, page_site, page_post, page_url, page_title, page_ctype, now),
            )

        for page in acc.posts:
            page_url = page["url"] or ""
            page_site = _post_column(page, "source_site", default="") or ""
            rel_rows = conn.execute(
                "SELECT * FROM releases WHERE post_id = ? ORDER BY id", (page["post_id"],)
            ).fetchall()
            # Rust release-desc batch (gradual #6): wrapper answers exact
            # Python when flag off / extension missing / unsafe row.
            try:
                import release_desc_fast as _rdf
                _descs = _rdf.describe_batch([
                    (rel["release_title"] or "", rel["quality"] or "",
                     rel["codec"] or "", rel["size"] or "",
                     rel["season"] or "", rel["episode"] or "",
                     rel["languages"] or "", page_site)
                    for rel in rel_rows])
                if len(_descs) != len(rel_rows):
                    raise ValueError("describe_batch length mismatch")
            except Exception:
                _descs = [release_descriptor.describe(
                    rel["release_title"] or "", rel["quality"] or "",
                    rel["codec"] or "", rel["size"] or "",
                    rel["season"] or "", rel["episode"] or "",
                    rel["languages"] or "", page_site) for rel in rel_rows]
            for rel, desc in zip(rel_rows, _descs):
                coverage, season_number, ep_count = _release_coverage(desc, rel["season"], family)
                rel_site = rel["source_site"] or page_site
                origin_url = (rel["origin_url"] if "origin_url" in rel.keys() else None) or page_url
                pkey = (
                    work_id, str(rel["release_title"] or "").strip().casefold(), rel_site,
                    origin_url, coverage, season_number, desc.get("resolution"),
                    desc.get("source_tag"), desc.get("codec"),
                    int(desc.get("size_bytes") or 0), desc.get("episode_range") or "",
                )
                release_id = print_index.get(pkey)
                derived_changed = False
                if release_id is None and not reset:
                    ikey = (work_id,
                            str(rel["release_title"] or "").strip().casefold(),
                            rel_site, origin_url, desc.get("resolution"),
                            desc.get("source_tag"), desc.get("codec"),
                            int(desc.get("size_bytes") or 0))
                    candidates = [rid for rid in seeded_identity.get(ikey, [])
                                  if rid not in claimed_seeded]
                    if len(candidates) == 1:
                        # Same print, new derivation: reclaim it instead
                        # of minting a duplicate beside the phantom.
                        release_id = candidates[0]
                        derived_changed = True
                        print_index[pkey] = release_id
                if release_id is not None:
                    if release_id in seeded_ids:
                        claimed_seeded.add(release_id)
                    # Same print re-emitted by a second scraper pass: keep one row,
                    # its links are still attached below.
                    counters["release_dups"] += 1
                    if release_id in seeded_ids:
                        # Cross-run reuse (reset=False): refresh the descriptor
                        # columns from the current ledger row. The print keeps
                        # its id, so its links and the evidence journal stay
                        # attached; created_at and the _finalize()-derived
                        # counts stay as they were.
                        conn.execute(
                            """
                            UPDATE cat_releases SET
                                coverage_type = ?, season_number = ?,
                                episode_range = ?, label = ?,
                                quality_label = ?, bit_depth = ?, hdr = ?, container = ?,
                                edition = ?, print_version = ?, release_group = ?,
                                size_per_episode_bytes = ?, audio_languages = ?,
                                audio_channels = ?, audio_codecs = ?, dual_audio = ?,
                                subtitle_mode = ?, subtitle_languages = ?, watermarked = ?,
                                official_print = ?, quality_score = ?, flags = ?,
                                descriptor_json = ?
                            WHERE id = ?
                            """,
                            (
                                coverage, season_number or None,
                                desc.get("episode_range") or "",
                                rel["release_title"],
                                desc.get("quality_label") or "", int(desc.get("bit_depth") or 0),
                                json.dumps(desc.get("hdr") or []), desc.get("container") or "unknown",
                                desc.get("edition") or "unknown", int(desc.get("version") or 0),
                                str(desc.get("release_group") or ""),
                                int(desc.get("size_per_episode_bytes") or 0),
                                json.dumps((desc.get("audio") or {}).get("languages") or []),
                                (desc.get("audio") or {}).get("channel_layout") or "unknown",
                                json.dumps((desc.get("audio") or {}).get("codecs") or []),
                                1 if (desc.get("audio") or {}).get("dual_audio") else 0,
                                "hardcoded" if (desc.get("subtitles") or {}).get("hardcoded")
                                else ("external" if (desc.get("subtitles") or {}).get("available") else "none"),
                                json.dumps((desc.get("subtitles") or {}).get("langs") or []),
                                1 if desc.get("watermarked") else 0, 1 if desc.get("official_print") else 0,
                                int(desc.get("quality_score") or 0), json.dumps(_flags_of(desc)),
                                json.dumps(desc, default=str), release_id,
                            ),
                        )
                        if derived_changed:
                            # The stored derivation was wrong (phantom
                            # range): its episode links are wrong too.
                            # Drop them and materialise what the print
                            # actually covers; episodes no print covers
                            # any more are pruned in _finalize.
                            conn.execute(
                                "DELETE FROM cat_release_episodes"
                                " WHERE release_id = ?", (release_id,))
                            raw_season = str(rel["season"] or "")
                            is_special = (
                                season_number == 0 and family == "series"
                                and _looks_special(
                                    raw_season, rel["release_title"] or ""))
                            _materialise_covered_episodes(
                                conn, counters, episode_index,
                                work_id=work_id, season_number=season_number,
                                season_type="special" if is_special else "regular",
                                coverage=coverage, desc=desc,
                                ep_count=ep_count, release_id=release_id,
                                label=rel["release_title"])
                else:
                    raw_season = str(rel["season"] or "")
                    is_special = (season_number == 0 and family == "series"
                                  and _looks_special(raw_season, rel["release_title"] or ""))
                    suspect = 1 if (season_number == 0 and family == "series"
                                    and not is_special) else 0
                    if suspect:
                        counters["suspect"] += 1
                    cur = conn.execute(
                        """
                        INSERT INTO cat_releases (work_id, season_number, label, source_site, origin_url,
                            coverage_type, episode_range, resolution, quality_label, source_tag, codec,
                            bit_depth, hdr, container, edition, print_version, release_group, size_bytes,
                            size_per_episode_bytes, audio_languages, audio_channels, audio_codecs,
                            dual_audio, subtitle_mode, subtitle_languages, watermarked, official_print,
                            quality_score, identity_suspect, flags, descriptor_json, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            work_id, season_number or None, rel["release_title"],
                            rel_site, origin_url,
                            coverage, desc.get("episode_range") or "", desc.get("resolution") or "unknown",
                            desc.get("quality_label") or "", desc.get("source_tag") or "unknown",
                            desc.get("codec") or "unknown", int(desc.get("bit_depth") or 0),
                            json.dumps(desc.get("hdr") or []), desc.get("container") or "unknown",
                            desc.get("edition") or "unknown", int(desc.get("version") or 0),
                            str(desc.get("release_group") or ""),
                            int(desc.get("size_bytes") or 0),
                            int(desc.get("size_per_episode_bytes") or 0),
                            json.dumps((desc.get("audio") or {}).get("languages") or []),
                            (desc.get("audio") or {}).get("channel_layout") or "unknown",
                            json.dumps((desc.get("audio") or {}).get("codecs") or []),
                            1 if (desc.get("audio") or {}).get("dual_audio") else 0,
                            "hardcoded" if (desc.get("subtitles") or {}).get("hardcoded")
                            else ("external" if (desc.get("subtitles") or {}).get("available") else "none"),
                            json.dumps((desc.get("subtitles") or {}).get("langs") or []),
                            1 if desc.get("watermarked") else 0, 1 if desc.get("official_print") else 0,
                            int(desc.get("quality_score") or 0), suspect, json.dumps(_flags_of(desc)),
                            json.dumps(desc, default=str), now,
                        ),
                    )
                    release_id = cur.lastrowid
                    if suspect:
                        _raise_review(
                            conn, kind="season_unresolved", work_id=work_id,
                            work_key=key, release_id=release_id, page_url=page_url,
                            now=now, detail={"label": rel["release_title"],
                                             "season": raw_season})
                    print_index[pkey] = release_id
                    counters["releases"] += 1
                    if displayable:
                        counters["releases_safe"] += 1

                    _materialise_covered_episodes(
                        conn, counters, episode_index, work_id=work_id,
                        season_number=season_number,
                        season_type="special" if is_special else "regular",
                        coverage=coverage, desc=desc, ep_count=ep_count,
                        release_id=release_id, label=rel["release_title"])

                # Session 107: the play path translates legacy release ids
                # through cat_id_map — but the map only ever held cat->cat
                # renumberings, never ledger->cat. Write the ledger row id
                # -> cat row id pair here, where both are in hand, so a
                # caller that persisted a legacy `releases.id` (the app
                # does) can resolve it once instead of pressing the wrong
                # film. Changed-only, like _record_id_map: an unchanged id
                # needs no row, because the translator falls back to the id
                # as given. Append-only across revs; _reset() never deletes
                # cat_id_map, and the newest rev wins at lookup time.
                if catalog_rev is not None and int(rel["id"]) != int(release_id):
                    conn.execute(
                        "INSERT OR REPLACE INTO cat_id_map"
                        " (kind, old_id, new_id, rev) VALUES"
                        " ('ledger_release', ?, ?, ?)",
                        (int(rel["id"]), int(release_id), int(catalog_rev)))
                    counters["ledger_release_mapped"] += 1

                for src in conn.execute(
                    "SELECT * FROM download_sources WHERE release_id = ? ORDER BY id", (rel["id"],)
                ).fetchall():
                    kind, playability = classify_link(
                        src["service"], src["source_url"], src["final_url"],
                        _pick_col(src, "playback_type", "url"), int(src["is_temporary"] or 0),
                    )
                    if kind == "dead_end":
                        counters["unattributed"] += 1
                    state = _link_state_of(src)
                    measured = _measured_evidence(src)
                    counters["link_state_" + state] = counters.get("link_state_" + state, 0) + 1
                    # Upsert, not INSERT OR IGNORE: the ledger-owned columns
                    # refresh on re-projection, while the probe-owned ones
                    # (state, http_status, latency_ms, speed_mbps,
                    # last_evidence_at, rank_score, expires_at) are preserved
                    # — apply_evidence() owns those, and the ledger's copy of
                    # them is at best equally fresh, usually staler. A fresh
                    # row still takes its state from _link_state_of() below.
                    conn.execute(
                        """
                        INSERT INTO cat_links (release_id, work_id, ledger_link_id,
                            source_site, service,
                            source_name, kind, url, final_url, resource_id, playability, state,
                            resumable, accepts_ranges, cors_open,
                            ephemeral, protocol, content_type, size_bytes, latency_ms, speed_mbps,
                            http_status, last_evidence_at, tier)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(release_id, url) DO UPDATE SET
                            work_id = excluded.work_id,
                            ledger_link_id = excluded.ledger_link_id,
                            source_site = excluded.source_site,
                            service = excluded.service,
                            source_name = excluded.source_name,
                            kind = excluded.kind,
                            final_url = excluded.final_url,
                            resource_id = excluded.resource_id,
                            playability = excluded.playability,
                            resumable = excluded.resumable,
                            accepts_ranges = excluded.accepts_ranges,
                            cors_open = excluded.cors_open,
                            ephemeral = excluded.ephemeral,
                            protocol = excluded.protocol,
                            content_type = excluded.content_type,
                            size_bytes = excluded.size_bytes,
                            tier = excluded.tier
                        """,
                        (release_id, work_id, src["id"], rel_site,
                         src["service"], src["source_name"], kind, src["source_url"], src["final_url"],
                         src["resource_id"], playability, state,
                         measured["resumable"], measured["accepts_ranges"], measured["cors_open"],
                         int(src["is_temporary"] or 0), _protocol_of(kind, playability),
                         measured["content_type"],
                         _pick_col(src, "file_size_bytes", None),
                         measured["latency_ms"], measured["speed_mbps"],
                         _pick_col(src, "http_status", None), measured["checked_at"],
                         1 if _is_tier1(src["service"]) else 2),
                    )
                    counters["links"] += 1

    if not reset:
        # A seeded print no ledger row claimed this run, whose stored
        # range is the resolution misread ("1-108" off "1080p", "1-480"
        # off "480p", "1-720" off "720p"), is the phantom duplicate a
        # pre-guard projection minted beside the corrected print: the
        # corrected print carries the same links, so deleting the
        # phantom (links + episode links + row) loses nothing and stops
        # it serving a 108/480/720-episode season. Narrow on purpose:
        # an unclaimed print of any other shape is left exactly as it
        # was — absence from one run is not proof of anything else.
        for rid, row in seeded_rows.items():
            if rid in claimed_seeded:
                continue
            match = re.fullmatch(r"\d+-(108|480|720)", row["episode_range"])
            if not match:
                continue
            token = {"108": "1080p", "480": "480p", "720": "720p"}[match.group(1)]
            if token not in row["label"].casefold():
                continue
            conn.execute("DELETE FROM cat_release_episodes WHERE release_id = ?",
                         (rid,))
            conn.execute("DELETE FROM cat_links WHERE release_id = ?", (rid,))
            conn.execute("DELETE FROM cat_releases WHERE id = ?", (rid,))
            counters["stale_prints_pruned"] += 1
        if counters["stale_prints_pruned"]:
            _progress(f"stale resolution-range prints pruned: "
                      f"{counters['stale_prints_pruned']}")
    conn.commit()
    counters["_episode_index"] = episode_index
    return counters


def _flags_of(desc: dict) -> list[str]:
    flags = []
    if desc.get("watermarked"):
        flags.append("watermarked")
    if not desc.get("official_print"):
        flags.append("unofficial")
    if desc.get("is_pack"):
        flags.append("pack")
    if (desc.get("edition") or "") in ("director_cut", "extended", "unrated", "remastered", "restored"):
        flags.append("alternate_edition")
    return flags


def _season_id(conn, work_id: int, season_number: int, counters: dict,
               season_type: str = "regular") -> int:
    number = int(season_number or 0)
    existing = conn.execute(
        "SELECT id FROM cat_seasons WHERE work_id = ? AND number = ? AND season_type = ?",
        (work_id, number, season_type),
    ).fetchone()
    if existing:
        return existing[0]
    cur = conn.execute(
        "INSERT INTO cat_seasons (work_id, number, season_type) VALUES (?, ?, ?)",
        (work_id, number, season_type),
    )
    counters["seasons"] += 1
    return cur.lastrowid


def _covered_episodes(desc: dict, coverage: str, ep_count: int) -> list[int]:
    """Concrete episodes one print stands for, capped so a 1000-episode batch
    label cannot fabricate a thousand catalog rows. Longer spans stay described by
    `coverage_type` + `episode_range` and are resolved when played."""
    if coverage == "whole_work":
        return []
    single = int(desc.get("episode") or 0)
    if coverage == "single_episode":
        return [single] if single else []
    lo, hi = _parse_range(desc.get("episode_range") or "")
    if coverage == "episode_range" and lo:
        if hi - lo + 1 > MAX_ENUMERATED_EPISODES:
            return []
        return list(range(lo, hi + 1)) if hi >= lo else [lo]
    if coverage == "season_pack":
        return []
    return [single] if single else []


def _pick_col(row, name, default):
    return row[name] if name in row.keys() and row[name] is not None else default


def _link_state_of(src) -> str:
    """What the ledger's `status` *means*, in projection vocabulary.

    The authority is `link_state`: a scraper wrote 'active' into every row at ingest
    and nothing verified it (HANDOFF_audit.md D7), so an 'active' with no probe
    evidence behind it projects as 'unchecked' — which scores 0 on liveness here and
    is a legal value on the v2 wire (api_v2.py §filters). A row that was measured, or
    explicitly marked dead/expired by a scraper or the healer, keeps its state.

    `cat_links.state` has a closed vocabulary (`unchecked|active|dead|expired|unknown`).
    `download_sources.status` has a wider one, and 'unverified' is the honest value the
    writer now stores for a source nobody probed (8c7488e, and test_database's
    test_an_unprobed_source_is_stored_as_unverified_not_active). Passing it through
    verbatim invented a fifth state that no reader knows how to score, so 'unverified'
    is folded into the same meaning as an absent verdict: measured evidence makes it
    'active', otherwise it is 'unchecked'.
    """
    status = str(_pick_col(src, "status", "") or "").strip().lower()
    if status in ("", "unverified", "active"):
        # Absent, honestly-unverified, and scraper-default-active all mean the same
        # thing here: nobody has looked at this endpoint. Only evidence promotes it.
        verified = any(_pick_col(src, name, None) not in (None, "", 0)
                       for name in ("checked_at", "last_checked_at", "http_status"))
        return "active" if verified else "unchecked"
    if status not in ("dead", "expired", "unknown"):
        # An out-of-vocabulary verdict must not become a projection state; treat the
        # row as unmeasured rather than inventing a value the wire contract forbids.
        return "unchecked"
    return status


def _measured_evidence(src) -> dict:
    """The probe facts a ledger row carries, shaped for `cat_links`.

    Everything defaults to "unknown" (0/None) so an unprobed link cannot win a rank
    on a field nobody filled in."""
    checked_at = _pick_col(src, "checked_at", None)
    if checked_at in (None, ""):
        stamp = _pick_col(src, "last_checked_at", None)
        checked_at = None
        if stamp:
            try:
                import datetime as _dt
                parsed = _dt.datetime.strptime(str(stamp)[:19], "%Y-%m-%d %H:%M:%S")
                checked_at = parsed.replace(tzinfo=_dt.timezone.utc).timestamp()
            except (ValueError, TypeError):
                checked_at = None
    ranges = 1 if int(_pick_col(src, "is_resumable", 0) or 0) else 0
    return {
        "resumable": ranges,
        "accepts_ranges": ranges,
        "cors_open": int(_pick_col(src, "cors_open", 0) or 0),
        "content_type": _pick_col(src, "mime_type", None),
        "speed_mbps": _pick_col(src, "speed_mbps", None),
        "latency_ms": _pick_col(src, "latency_ms", None),
        "checked_at": checked_at,
    }


def _protocol_of(kind: str, playability: str) -> str:
    """The medium this link's URL shape promises. A guess, and the weakest one
    on the row: whenever `apply_evidence()` has a probe that sniffed the bytes
    (`link_health._sniff` names `#EXTM3U`/MPEG-DASH directly), the probe's answer
    replaces this one — see `_blend_link`."""
    if kind == "hls_manifest":
        return "hls"
    if kind == "dash_manifest":
        return "dash"
    if playability in ("stream", "download", "both"):
        return "progressive"
    if kind in ("embed", "cloud_page", "bridge"):
        return "html"
    return "unknown"


def _is_tier1(service) -> bool:
    return str(service or "").strip().casefold() in {
        "pixeldrain", "vegadrive", "hubcloud_10g", "fsl_r2", "google_cdn", "fastdl", "hubcdn",
    }


# ── Review queue (S13 / A9) ──────────────────────────────────────────────────

def _raise_review(conn, *, kind: str, work_id, work_key: str, detail: dict,
                  release_id=None, page_url=None, now: float):
    """Insert one queue row, honouring a durable admin resolution.

    Resolutions live in `cat_review_resolutions` keyed by (kind, work_key,
    detail-signature) because `_reset()` re-mints the queue — and the numeric
    ids behind it — on every rebuild. A resolved rule therefore STAYS resolved
    across rebuilds, and only re-opens when the underlying label/identity data
    actually changes the signature.
    """
    signature = json.dumps(detail, sort_keys=True, default=str)
    resolved = conn.execute(
        "SELECT resolved_at FROM cat_review_resolutions"
        " WHERE kind = ? AND work_key = ? AND signature = ?",
        (kind, str(work_key), signature)).fetchone()
    # reset=False re-raises the same finding on every run (the queue is only
    # wiped by _reset); skip when an identical row already stands, in any
    # state — resolve_reviews() stamps the existing row when it settles, so
    # re-inserting would only duplicate the queue.
    existing = conn.execute(
        "SELECT 1 FROM cat_review_queue WHERE kind = ? AND work_id IS ?"
        " AND release_id IS ? AND detail = ?",
        (kind, work_id, release_id, signature)).fetchone()
    if existing:
        return bool(resolved)
    conn.execute(
        "INSERT INTO cat_review_queue (kind, work_id, release_id, page_url, detail,"
        " raised_at, resolved_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (kind, work_id, release_id, page_url, signature, now,
         float(resolved[0]) if resolved else None))
    return bool(resolved)


def _trusted_season_span(conn, work_id: int, season_number, season_id: int) -> int:
    """Highest episode a season's own evidence proves, ignoring pack links.

    Per-episode prints (any coverage but `season_pack`) covering episodes
    in the season are the primary evidence; a pack label's explicit span
    hint (`EP(01-24)`, `24EP`) is the pack's own claim and also counts.
    Pack episode-links deliberately do not: they are what pack expansion
    materialised from a possibly-phantom span, so letting them prove the
    span would be circular. 0 when neither names anything.
    """
    row = conn.execute(
        "SELECT COALESCE(MAX(e.number), 0) FROM cat_release_episodes re"
        " JOIN cat_episodes e ON e.id = re.episode_id"
        " JOIN cat_releases r ON r.id = re.release_id"
        " WHERE e.season_id = ? AND r.coverage_type != 'season_pack'",
        (int(season_id),)).fetchone()
    trusted = int(row[0] or 0)
    for (label,) in conn.execute(
            "SELECT label FROM cat_releases WHERE work_id = ?"
            " AND season_number IS ? AND coverage_type = 'season_pack'",
            (int(work_id), season_number)):
        hint = _pack_span(str(label or ""))
        if hint:
            trusted = max(trusted, hint[1])
    return trusted


def _prune_pack_phantom_links(conn, counters) -> None:
    """Cut pack links to phantom episodes beyond a season's proven span.

    The 2026-12-11 dry-run: pruning resolution-range prints took Peaky
    Blinders 648 -> 444, not 36. Seasons 3/4 reconciled (108 -> 6), but
    S1/S2/S5/S6 each carry a surviving empty-range `season_pack` print
    whose episode-links cover all 108 phantom episodes, so the orphan
    prune kept every phantom and pack expansion's `max_known=108`
    preserved the span. The pack link is the only thing keeping those
    episodes alive; cutting it lets the orphan prune finish the job.

    Narrow on purpose, same spirit as the stale-duplicate prune: only a
    season whose highest episode is exactly a resolution-misread span
    (108/480/720) AND whose proven span (`_trusted_season_span`) is
    shorter loses pack links, and only beyond that proven span. A legit
    108-episode season with per-episode prints proves 108 and is
    untouched; a legit long season (120 real prints) is not a phantom
    span at all; a pack-only season with no per-episode evidence proves
    nothing and keeps its links — absence of evidence is not proof the
    pack is lying. Episodes themselves are deleted by the orphan prune
    that runs right after this.
    """
    marks = ", ".join("?" for _ in PHANTOM_EPISODE_SPANS)
    candidates = conn.execute(
        "SELECT s.id, s.work_id, s.number, MAX(e.number) AS span"
        " FROM cat_seasons s JOIN cat_episodes e ON e.season_id = s.id"
        f" GROUP BY s.id HAVING span IN ({marks})",
        PHANTOM_EPISODE_SPANS).fetchall()
    for season_id, work_id, season_number, span in candidates:
        trusted = _trusted_season_span(conn, int(work_id), season_number,
                                       int(season_id))
        if not 0 < trusted < int(span):
            continue
        cursor = conn.execute(
            "DELETE FROM cat_release_episodes WHERE release_id IN"
            " (SELECT id FROM cat_releases WHERE work_id = ?"
            "  AND season_number IS ? AND coverage_type = 'season_pack')"
            " AND episode_id IN (SELECT id FROM cat_episodes"
            "  WHERE season_id = ? AND number > ?)",
            (int(work_id), season_number, int(season_id), trusted))
        if cursor.rowcount > 0:
            counters["pack_phantom_links_pruned"] += cursor.rowcount
    if counters["pack_phantom_links_pruned"]:
        _progress("pack phantom episode links pruned: "
                  f"{counters['pack_phantom_links_pruned']}")


def _expand_season_packs(conn, counters, now) -> None:
    """Materialize the episodes a season pack stands for (G-2), so a pack-only
    season is enumerable and `best_release_id` can point at the pack.

    The span must come from data the ledger actually carries: an `EP(01-12)` or
    `12EP`/`12 Episodes` figure on the pack's own label, or the highest episode
    number already projected in that season from per-episode prints. When neither
    names a span the season honestly keeps zero episodes and every unresolvable
    pack raises `season_pack_span_unresolved` for a human.
    """
    for pack in _select_dicts(
            conn,
            """
            SELECT r.id AS id, r.work_id AS work_id, w.work_key AS work_key,
                   r.season_number AS season_number, r.label AS label, s.id AS season_id
            FROM cat_releases r
            JOIN cat_works w ON w.id = r.work_id
            JOIN cat_seasons s ON s.work_id = r.work_id AND s.number = r.season_number
            WHERE r.coverage_type = 'season_pack' AND r.season_number IS NOT NULL
            ORDER BY r.id
            """):
        hint = _pack_span(str(pack["label"] or ""))
        max_known = int(conn.execute(
            "SELECT COALESCE(MAX(number), 0) FROM cat_episodes WHERE season_id = ?",
            (int(pack["season_id"]),)).fetchone()[0])
        if max_known in PHANTOM_EPISODE_SPANS:
            # A phantom span must not prove itself: when per-episode
            # prints / pack hints prove a shorter season, cap the span
            # there instead of re-linking (or re-creating) phantoms the
            # prune just cut. No proven span -> max_known stands, as
            # before: a pack-only season keeps its materialised span.
            trusted = _trusted_season_span(
                conn, int(pack["work_id"]), pack["season_number"],
                int(pack["season_id"]))
            if 0 < trusted < max_known:
                max_known = trusted
        lo, hi = hint if hint else (1, max_known)
        if hint and max_known > hi:
            hi = max_known
        if hi < lo or hi > MAX_ENUMERATED_EPISODES:
            _raise_review(
                conn, kind="season_pack_span_unresolved", work_id=int(pack["work_id"]),
                work_key=str(pack["work_key"]), release_id=int(pack["id"]), now=now,
                detail={"label": pack["label"], "season": pack["season_number"]})
            continue
        known = {int(row[0]): int(row[1]) for row in conn.execute(
            "SELECT number, id FROM cat_episodes WHERE season_id = ?", (int(pack["season_id"]),))}
        for number in range(lo, hi + 1):
            episode_id = known.get(number)
            if episode_id is None:
                cur = conn.execute(
                    "INSERT INTO cat_episodes (work_id, season_id, number) VALUES (?, ?, ?)",
                    (int(pack["work_id"]), int(pack["season_id"]), number))
                episode_id = int(cur.lastrowid)
                known[number] = episode_id
                counters["episodes"] += 1
            conn.execute(
                "INSERT OR IGNORE INTO cat_release_episodes (release_id, episode_id, ordinal)"
                " VALUES (?, ?, ?)", (int(pack["id"]), episode_id, number))


def _raise_identity_reviews(conn, now) -> None:
    """Review kinds the projector can raise from projected data alone (§4.1/A9).

    `year_conflict`: same family + normalized title, years within 2, no external
    id (a real merge candidate the key refused to guess). `external_id_conflict`:
    an external-id merge whose site titles share no word at all — probably one
    wrong tmdb/imdb id on a scraper page. Both are informational: they mark the
    works suspect; they never merge, split or hide anything.
    """
    by_base: dict = {}
    for row in conn.execute(
            "SELECT id, work_key, year FROM cat_works"
            " WHERE (imdb_id IS NULL OR imdb_id = '') AND tmdb_id IS NULL"
            " AND work_key NOT LIKE 'imdb:%' AND work_key NOT LIKE 'tmdb:%'"
            " ORDER BY id"):
        base, _, year_text = str(row["work_key"]).rpartition(":")
        try:
            year = int(year_text)
        except (TypeError, ValueError):
            continue
        by_base.setdefault(base, []).append((int(row["id"]), str(row["work_key"]), year))
    for base, entries in sorted(by_base.items()):
        for index in range(len(entries)):
            work_id, work_key, year = entries[index]
            for other_id, other_key, other_year in entries[index + 1:]:
                gap = abs(year - other_year)
                if 0 < gap <= 2:
                    for wid, wkey, sib, sib_key in ((work_id, work_key, other_id, other_key),
                                                    (other_id, other_key, work_id, work_key)):
                        _raise_review(
                            conn, kind="year_conflict", work_id=wid, work_key=wkey, now=now,
                            detail={"base": base, "sibling_work_key": sib_key,
                                    "sibling_work_id": sib, "years": sorted([year, other_year])})

    for work in conn.execute(
            "SELECT id, work_key, title FROM cat_works"
            " WHERE work_key LIKE 'imdb:%' OR work_key LIKE 'tmdb:%' ORDER BY id"):
        own = {t for t in normalize_title(str(work["title"] or "")).split() if not t.isdigit()}
        if not own:
            continue
        seen: set = set()
        for alias in conn.execute(
                "SELECT DISTINCT alias FROM cat_work_aliases WHERE work_id = ? ORDER BY alias",
                (int(work["id"]),)):
            tokens = {t for t in normalize_title(str(alias[0] or "")).split() if not t.isdigit()}
            fingerprint = tuple(sorted(tokens))
            if not tokens or fingerprint in seen:
                continue
            seen.add(fingerprint)
            if not (tokens & own):
                _raise_review(
                    conn, kind="external_id_conflict", work_id=int(work["id"]),
                    work_key=str(work["work_key"]), now=now,
                    detail={"alias": alias[0], "title": work["title"],
                            "work_key": work["work_key"]})


def _derive_season_titles(conn) -> None:
    """`Season 2: Exams` names the season; a label that only numbers it leaves NULL."""
    titles: dict = {}
    for row in conn.execute(
            "SELECT work_id, season_number, label FROM cat_releases"
            " WHERE season_number IS NOT NULL AND label IS NOT NULL ORDER BY id"):
        title = _season_title_from_label(str(row["label"] or ""))
        if title:
            titles.setdefault((int(row["work_id"]), int(row["season_number"])), title)
    for (work_id, number), title in titles.items():
        conn.execute(
            "UPDATE cat_seasons SET title = COALESCE(title, ?) WHERE work_id = ? AND number = ?",
            (title, work_id, number))


def _derive_work_runtimes(conn) -> None:
    """Runtime exists here only when a label literally says `120min`; the first
    print that names one wins, everything else honestly stays NULL."""
    runtimes: dict = {}
    for row in conn.execute(
            "SELECT work_id, label FROM cat_releases WHERE label IS NOT NULL ORDER BY id"):
        m = _RUNTIME_RE.search(str(row["label"] or ""))
        if m and 5 <= int(m.group(1)) <= 600:
            runtimes.setdefault(int(row["work_id"]), int(m.group(1)))
    for work_id, minutes in runtimes.items():
        conn.execute("UPDATE cat_works SET runtime_minutes = ?"
                     " WHERE id = ? AND runtime_minutes IS NULL", (minutes, work_id))


def _derive_parts(conn, counters) -> None:
    """`cat_parts` is per-work structure, not per-label trivia: parts materialize
    only when ONE work carries at least two distinct Part/Chapter/Disc numbers on
    its prints (§S4), which proves the site split the work across parts. A lone
    `Krrish Part 3` title is a sequel work, not a part of one — never a row here.
    """
    per_work: dict = {}
    for row in conn.execute(
            "SELECT id, work_id, label FROM cat_releases WHERE label IS NOT NULL ORDER BY id"):
        part = _part_number(str(row["label"] or ""))
        if part:
            per_work.setdefault(int(row["work_id"]), []).append((int(row["id"]), part, row["label"]))
    for work_id, hits in sorted(per_work.items()):
        numbers = sorted({part for _, part, _ in hits})
        if len(numbers) < 2:
            continue
        for part in numbers:
            label = next(label for _, hit_part, label in hits if hit_part == part)
            m = _PART_RE.search(str(label or ""))
            title = m.group(0).title() if m else f"Part {part}"
            conn.execute("INSERT OR IGNORE INTO cat_parts (work_id, number, title) VALUES (?, ?, ?)",
                         (work_id, part, title))
            counters["parts"] += 1
        for release_id, part, _label in hits:
            conn.execute("UPDATE cat_releases SET part_number = ? WHERE id = ?",
                         (part, release_id))


# ── Id stability across rebuilds (§3 / A2) ───────────────────────────────────

_RELEASE_KEY_SQL = (
    "SELECT r.id AS id, w.work_key AS work_key, r.label AS label,"
    " r.source_site AS source_site, r.origin_url AS origin_url,"
    " r.coverage_type AS coverage_type, r.season_number AS season_number,"
    " r.episode_range AS episode_range, r.resolution AS resolution,"
    " r.source_tag AS source_tag, r.codec AS codec, r.size_bytes AS size_bytes"
    " FROM cat_releases r JOIN cat_works w ON w.id = r.work_id ORDER BY r.id")


def _stable_id_lists(conn) -> dict:
    """{kind: {stable key: [row ids in id order]}} for the current projection."""
    works: dict = {}
    releases: dict = {}
    links: dict = {}
    if _has_table(conn, "cat_works"):
        for row in conn.execute("SELECT id, work_key FROM cat_works ORDER BY id"):
            works.setdefault(str(row["work_key"]), []).append(int(row["id"]))
    if _has_table(conn, "cat_releases"):
        for row in _select_dicts(conn, _RELEASE_KEY_SQL):
            key = (str(row["work_key"]), str(row["label"] or "").strip(),
                   str(row["source_site"] or ""), str(row["origin_url"] or ""),
                   str(row["coverage_type"]), row["season_number"],
                   str(row["episode_range"] or ""), str(row["resolution"] or ""),
                   str(row["source_tag"] or ""), str(row["codec"] or ""),
                   int(row["size_bytes"] or 0))
            releases.setdefault(key, []).append(int(row["id"]))
    if _has_table(conn, "cat_links"):
        for row in conn.execute(
                "SELECT id, COALESCE(NULLIF(url, ''), final_url) AS target"
                " FROM cat_links ORDER BY id"):
            if row[0] is not None and row[1]:
                links.setdefault(str(row[1]), []).append(int(row[0]))
    return {"work": works, "release": releases, "link": links}


def _prune_stale_ledger_release_map(conn: sqlite3.Connection) -> int:
    """Delete `ledger_release` map rows for ledger releases that no longer exist.

    `_project_pages` only writes a ledger_release row for a ledger release it
    processes; once a release is deleted from `releases` (the source site
    removed it), the projector stops writing for it — but `cat_id_map` is
    append-only and `_reset()` never deletes it, so the stale newest-rev row
    survives and the translator keeps resolving the dead id to a wrong print
    (1-8: 22928 -> 47703 Arthur Christmas). This prune removes exactly those
    rows: a ledger_release old_id with no `releases` row has nothing to
    translate to, so the translator falls back to the id as given. Only
    kind='ledger_release' — the cat->cat kinds from `_record_id_map` and the
    fold have different staleness semantics and are untouched. Runs on every
    projection; `project()` always reads the full ledger, so a missing old_id
    means the release is genuinely gone, not just not-yet-ingested.
    """
    cur = conn.execute(
        "DELETE FROM cat_id_map"
        " WHERE kind = 'ledger_release'"
        " AND NOT EXISTS (SELECT 1 FROM releases"
        " WHERE releases.id = cat_id_map.old_id)"
    )
    return cur.rowcount


def _record_id_map(conn, before: dict, rev: int) -> int:
    """Write (kind, old_id -> new_id, rev) for every row a rebuild renumbered.

    The delete+insert projector stays honest (ids still churn); what the churn
    loses, this journal wins: a caller that persisted numeric ids can resolve
    them once against the new projection instead of guessing. Duplicate stable
    keys (the same url on two prints) are paired in id order.
    """
    after = _stable_id_lists(conn)
    written = 0
    for kind, old_lists in before.items():
        new_lists = after.get(kind) or {}
        for key, old_ids in old_lists.items():
            new_ids = new_lists.get(key)
            if not new_ids:
                continue
            for index, old_id in enumerate(old_ids):
                if index >= len(new_ids):
                    break
                new_id = new_ids[index]
                if new_id != old_id:
                    conn.execute(
                        "INSERT OR REPLACE INTO cat_id_map (kind, old_id, new_id, rev)"
                        " VALUES (?, ?, ?, ?)", (kind, old_id, new_id, rev))
                    written += 1
    return written


def _finalize(conn, works, work_ids, now, counters) -> None:
    """Roll up counts, availability, best print per episode and default entitlements."""
    # One grouped pass over the links, not three correlated COUNT subqueries per print.
    # The old shape probed the link index three times for each of 1.3M prints; grouping
    # once by release_id reads every link a single time and leaves prints with no links
    # at their NOT NULL DEFAULT 0, which is the same answer.
    conn.execute(
        """
        UPDATE cat_releases SET
            link_count = agg.total,
            streamable_count = agg.streamable,
            downloadable_count = agg.downloadable
        FROM (
            SELECT release_id,
                   COUNT(*) AS total,
                   -- Backend-loop item 14: playability alone used to count a
                   -- link streamable/downloadable, so an expired link was
                   -- counted playable while its state said dead — one link,
                   -- two verdicts. Only a link whose state does not already
                   -- say unplayable may count; the rows themselves are still
                   -- counted in link_count (zero data loss).
                   SUM(playability IN ('stream', 'both')
                       AND state NOT IN ('dead', 'expired')) AS streamable,
                   SUM(playability IN ('download', 'both', 'resolve_required')
                       AND state NOT IN ('dead', 'expired')) AS downloadable
            FROM cat_links
            GROUP BY release_id
        ) agg
        WHERE agg.release_id = cat_releases.id
        """
    )
    _stage(conn, "link counts")
    conn.execute(f"UPDATE cat_links SET rank_score = {RANK_SCORE_EXPR}")
    _stage(conn, "rank scores")
    # Phantom-episode prune (2026-12-11): an episode row no print covers
    # is not an episode — it is the residue of a derivation that changed
    # (the 1-108 resolution range enumerated 108 rows; after the print
    # reconciles to single_episode, 7..108 are covered by nothing).
    # Prune BEFORE pack expansion, or a pack's max_known span would
    # re-link the phantoms and keep the inflated season alive. Pack-
    # materialised episodes carry their pack link, so they survive —
    # except phantom-span seasons, where the pack link is the residue
    # keeping the phantoms alive and is cut first (Peaky Blinders
    # S1/S2/S5/S6 stayed at 108 in the 2026-12-11 dry-run).
    _prune_pack_phantom_links(conn, counters)
    cursor = conn.execute(
        "DELETE FROM cat_episodes WHERE NOT EXISTS ("
        " SELECT 1 FROM cat_release_episodes re"
        " WHERE re.episode_id = cat_episodes.id)")
    counters["episodes_pruned"] = cursor.rowcount if cursor.rowcount > 0 else 0
    if counters["episodes_pruned"]:
        _progress(f"phantom episodes pruned: {counters['episodes_pruned']}")
    _expand_season_packs(conn, counters, now)
    _raise_identity_reviews(conn, now)
    _stage(conn, "season packs expanded, identity reviews raised")
    # A durable resolution clears the print's suspect flag even though the label
    # data still re-raises the (now-resolved) queue row on every rebuild.
    conn.execute(
        """
        UPDATE cat_releases SET identity_suspect = COALESCE((
            SELECT 1 FROM cat_review_queue q
            WHERE q.release_id = cat_releases.id AND q.resolved_at IS NULL), 0)
        """
    )
    conn.execute("UPDATE cat_episodes SET absolute_number = NULL")
    conn.execute(
        """
        WITH ordered AS (
            SELECT e.id, ROW_NUMBER() OVER (PARTITION BY w.id ORDER BY s.number, e.number) AS rn
            FROM cat_episodes e
            JOIN cat_seasons s ON s.id = e.season_id
            JOIN cat_works w ON w.id = e.work_id
        )
        UPDATE cat_episodes SET absolute_number = (SELECT rn FROM ordered WHERE ordered.id = cat_episodes.id)
        """
    )
    _stage(conn, "suspect flags and absolute episode numbers")
    # Best print per episode: quality first, then the fresher capture (a REPACK or
    # v2 wins its tie against v1 — §5.2), then the later-projected row. An expanded
    # season pack may win when it is the streamable covering print. Prints with an
    # unresolved identity review are excluded (S13).
    conn.execute(
        """
        UPDATE cat_episodes SET best_release_id = (
            SELECT re.release_id FROM cat_release_episodes re
            JOIN cat_releases r ON r.id = re.release_id
            WHERE re.episode_id = cat_episodes.id
              AND r.coverage_type IN ('single_episode', 'episode_range', 'season_pack')
              AND r.streamable_count > 0 AND r.identity_suspect = 0
            ORDER BY r.quality_score DESC, r.print_version DESC, r.id DESC LIMIT 1
        ) WHERE EXISTS (
            SELECT 1 FROM cat_release_episodes re
            JOIN cat_releases r ON r.id = re.release_id
            WHERE re.episode_id = cat_episodes.id
              AND r.coverage_type IN ('single_episode', 'episode_range', 'season_pack')
              AND r.streamable_count > 0 AND r.identity_suspect = 0
        )
        """
    )
    conn.execute(
        """
        UPDATE cat_seasons SET episode_count = (
            SELECT COUNT(*) FROM cat_episodes e WHERE e.season_id = cat_seasons.id)
        """
    )
    _stage(conn, "best print per episode, season counts")
    _derive_season_titles(conn)
    _derive_work_runtimes(conn)
    _derive_parts(conn, counters)
    _stage(conn, "season titles, runtimes, parts")
    # The FTS5 search index (Session 123): the v2 search already accelerates
    # with `cat_works_fts` when it exists and falls back to the LIKE scan
    # when it does not — but nothing ever built the table. Rebuild it here,
    # when cat_works and cat_work_aliases are final. A build failure is a
    # warning, never a gate: the search keeps working on the LIKE scan.
    try:
        import fts_search

        _stage(conn, "fts index: %s" % (fts_search.rebuild_fts(conn),))
    except Exception as ex:      # noqa: BLE001 — the index is an accelerator, not a gate
        _progress(f"fts index skipped: {ex}")
    # The needle-vocabulary snapshot (Session 147, text half self-check
    # 2026-11-16): _ensure_schema() runs site_needles() and
    # site_text_needles() at every process start, and their DISTINCT scans
    # over download_sources and posts cost ~14s on the live catalog
    # (measured 2026-11-15) — the first request after a restart 504s. The
    # projection rebuilds both snapshots here, when the ledger is final;
    # site_needles() reads ~1,300 rows from one and site_text_needles()
    # ~30 from the other instead, and stamps both snapshots with the same
    # `now` the outer projection stamps `projected_at` with, so a stale
    # snapshot is detected and ignored. A build failure is a warning, never
    # a gate: the live scan is the fallback.
    try:
        count = _redact().rebuild_site_needle_snapshot(conn)
        conn.execute(
            "INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('needle_snapshot_at', ?)",
            (str(now),),
        )
        _stage(conn, "needle snapshot: %d values" % count)
    except Exception as ex:      # noqa: BLE001 — the snapshot is an accelerator, not a gate
        _progress(f"needle snapshot skipped: {ex}")
    # The language bridge (Session 151): a Hindi browse paid 113s cold / 4-6s
    # warm on the live catalog (measured 2026-11-15) — the correlated EXISTS
    # over 1.7M cat_releases rows, which sqlite3 .expert says no index fixes.
    # The projection rebuilds cat_work_languages here, when cat_works and
    # cat_releases are final; browse() reads one indexed EXISTS over it
    # instead, and stamps the bridge with the same `now` the outer projection
    # stamps `projected_at` with, so a stale bridge is detected and ignored.
    # A build failure is a warning, never a gate: the EXISTS is the fallback.
    try:
        count = _catalog_api().rebuild_language_bridge(conn)
        conn.execute(
            "INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('language_bridge_at', ?)",
            (str(now),),
        )
        _stage(conn, "language bridge: %d rows" % count)
    except Exception as ex:      # noqa: BLE001 — the bridge is an accelerator, not a gate
        _progress(f"language bridge skipped: {ex}")
    conn.execute(
        """
        UPDATE cat_works SET
            release_count = (SELECT COUNT(*) FROM cat_releases r WHERE r.work_id = cat_works.id),
            episode_count = (SELECT COUNT(*) FROM cat_episodes e WHERE e.work_id = cat_works.id),
            site_count = (SELECT COUNT(DISTINCT s.source_site) FROM cat_work_sites s WHERE s.work_id = cat_works.id),
            max_resolution = (
                SELECT r.resolution FROM cat_releases r WHERE r.work_id = cat_works.id
                  AND r.resolution <> 'unknown'
                ORDER BY r.quality_score DESC, r.print_version DESC, r.id DESC LIMIT 1),
            best_quality_score = COALESCE(
                (SELECT MAX(r.quality_score) FROM cat_releases r WHERE r.work_id = cat_works.id), 0),
            available_stream = COALESCE((
                SELECT 1 FROM cat_releases r WHERE r.work_id = cat_works.id AND r.streamable_count > 0), 0),
            available_download = COALESCE((
                SELECT 1 FROM cat_releases r WHERE r.work_id = cat_works.id AND r.downloadable_count > 0), 0),
            identity_suspect = COALESCE((
                SELECT 1 FROM cat_review_queue q WHERE q.work_id = cat_works.id AND q.resolved_at IS NULL), 0),
            updated_at = ?
        """,
        (now,),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO cat_entitlements (work_id, release_id, model,
                                                display_priority, ownership, updated_at)
        SELECT id, NULL, 'free', 10, 'permanent', ? FROM cat_works
        """,
        (now,),
    )
    _reapply_entitlement_rules(conn, now)
    _stage(conn, "work roll-ups and entitlements")
    # Serve gate (2026-12-11): materialise `proven` now that links,
    # suspect flags and posters are final. One grouped pass at projection
    # time; link-state sync keeps it fresh between projections. A failure
    # here must not fail the projection — the gate is OFF by default and
    # the column simply stays at its previous values.
    try:
        import serve_gate

        _stage(conn, "serve-gate proven: %d works" % (
            serve_gate.refresh_proven(conn),))
    except Exception as ex:      # noqa: BLE001 — gate is opt-in, not a gate
        _progress(f"serve-gate proven refresh skipped: {ex}")
    # Re-apply the durable offset ledger onto the freshly built episode links.
    conn.execute(
        """
        UPDATE cat_release_episodes SET offset_seconds = (
            SELECT o.offset_seconds FROM cat_offsets o
            JOIN cat_releases r ON r.id = cat_release_episodes.release_id
            JOIN cat_works w ON w.id = r.work_id
            JOIN cat_episodes e ON e.id = cat_release_episodes.episode_id
            WHERE o.work_key = w.work_key AND o.season_number = COALESCE(r.season_number, 0)
              AND o.episode_number = e.number
              AND (o.release_label = '' OR o.release_label = r.label)
            ORDER BY o.updated_at DESC LIMIT 1
        ), chapter_title = COALESCE(cat_release_episodes.chapter_title, (
            SELECT o.chapter_title FROM cat_offsets o
            JOIN cat_releases r ON r.id = cat_release_episodes.release_id
            JOIN cat_works w ON w.id = r.work_id
            JOIN cat_episodes e ON e.id = cat_release_episodes.episode_id
            WHERE o.work_key = w.work_key AND o.season_number = COALESCE(r.season_number, 0)
              AND o.episode_number = e.number
              AND (o.release_label = '' OR o.release_label = r.label)
            ORDER BY o.updated_at DESC LIMIT 1
        ))
        WHERE EXISTS (
            SELECT 1 FROM cat_offsets o
            JOIN cat_releases r ON r.id = cat_release_episodes.release_id
            JOIN cat_works w ON w.id = r.work_id
            JOIN cat_episodes e ON e.id = cat_release_episodes.episode_id
            WHERE o.work_key = w.work_key AND o.season_number = COALESCE(r.season_number, 0)
              AND o.episode_number = e.number
              AND (o.release_label = '' OR o.release_label = r.label)
        )
        """
    )
    # 2026-11-15, SQLite report #4: ANALYZE after the bulk load, so the
    # planner's stats (sqlite_stat1) reflect the tables the projection just
    # rebuilt — the FTS/needle/bridge rebuilds and the roll-ups all change
    # row counts, and stale stats are what turn an indexed lookup into a
    # full scan. Runs after every write in this function, before the final
    # commit. A failure is a warning, never a gate (same pattern as the FTS
    # / needle / bridge blocks above).
    try:
        conn.execute("ANALYZE")
        stat_rows = conn.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()[0]
        _stage(conn, "analyze: %d stat rows" % stat_rows)
    except Exception as ex:  # noqa: BLE001 — stats are an accelerator, not a gate
        _progress(f"analyze skipped: {ex}")
    conn.commit()


def record_offset(conn, *, work_key: str, episode_number: int, offset_seconds: int,
                  season_number: int = 0, release_label: str = "",
                  chapter_title: str | None = None) -> dict:
    """Store a learned pack offset (or a chapter name) against stable identity.

    Every report is counted in `cat_offset_votes` first; the value published to
    `cat_offsets` is the vote winner, so a single wrong report cannot silently
    shift everyone's playback once an offset has `OFFSET_QUORUM` confirmations.
    A fresh position needs a strict plurality; ties keep the incumbent. Returns
    the published row's `{offset_seconds, confirmed_by, offsets_rev, quorum}`.
    """
    ensure_schema(conn)
    now = time.time()
    season_number = int(season_number or 0)
    episode_number = int(episode_number)
    release_label = release_label or ""
    offset_seconds = int(offset_seconds)
    conn.execute(
        """
        INSERT INTO cat_offset_votes (work_key, season_number, episode_number,
                                      release_label, offset_seconds, votes, updated_at)
        VALUES (?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT(work_key, season_number, episode_number, release_label, offset_seconds)
        DO UPDATE SET votes = cat_offset_votes.votes + 1, updated_at = excluded.updated_at
        """,
        (work_key, season_number, episode_number, release_label, offset_seconds, now),
    )
    current = conn.execute(
        """
        SELECT offset_seconds, confirmed_by FROM cat_offsets
        WHERE work_key = ? AND season_number = ? AND episode_number = ? AND release_label = ?
        """, (work_key, season_number, episode_number, release_label)).fetchone()
    # A pre-majority offset had no vote ledger; seed its stored confirmations so
    # history is not discarded when the first new report arrives.
    if current is not None and not conn.execute(
        """
        SELECT 1 FROM cat_offset_votes WHERE work_key = ? AND season_number = ?
          AND episode_number = ? AND release_label = ? AND offset_seconds = ?
        """, (work_key, season_number, episode_number, release_label,
              int(current[0]))).fetchone():
        conn.execute(
            """
            INSERT OR REPLACE INTO cat_offset_votes (work_key, season_number, episode_number,
                                                     release_label, offset_seconds, votes, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (work_key, season_number, episode_number, release_label,
             int(current[0]), max(int(current[1] or 0), 1), now),
        )
    voted = conn.execute(
        """
        SELECT offset_seconds, votes FROM cat_offset_votes
        WHERE work_key = ? AND season_number = ? AND episode_number = ? AND release_label = ?
        ORDER BY votes DESC, offset_seconds ASC
        """, (work_key, season_number, episode_number, release_label)).fetchall()
    winner, votes = int(voted[0][0]), int(voted[0][1])
    incumbent = int(current[0]) if current is not None else None
    if incumbent is not None and incumbent != winner:
        inc_votes = next((int(v) for o, v in voted if int(o) == incumbent), 0)
        if inc_votes >= votes:
            winner, votes = incumbent, inc_votes
    changed = current is None or int(current[0]) != winner or bool(chapter_title)
    conn.execute(
        """
        INSERT INTO cat_offsets (work_key, season_number, episode_number, release_label,
                                 offset_seconds, chapter_title, confirmed_by, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(work_key, season_number, episode_number, release_label) DO UPDATE SET
            offset_seconds = excluded.offset_seconds,
            chapter_title = COALESCE(excluded.chapter_title, cat_offsets.chapter_title),
            confirmed_by = excluded.confirmed_by,
            updated_at = excluded.updated_at
        """,
        (work_key, season_number, episode_number, release_label,
         winner, chapter_title, votes, now),
    )
    offsets_rev = _bump_rev(conn, "offsets_rev") if changed else _read_rev(conn, "offsets_rev")
    conn.commit()
    return {"offset_seconds": winner, "confirmed_by": votes,
            "offsets_rev": offsets_rev, "quorum": OFFSET_QUORUM}


# ── Entitlements (A12) ───────────────────────────────────────────────────────

def derive_display_priority(model: str, price_minor: int = 0) -> int:
    """Offer sort weight (§11.2): free first, purchase last; unknown models last."""
    return DISPLAY_PRIORITY.get(str(model or "").strip().casefold(), 100)


def _upsert_entitlement(conn, *, work_id: int, release_id, model: str,
                        price_minor: int, currency: str, region, geo_allow, geo_deny,
                        valid_from, valid_until, rental_hours, ownership,
                        requires_account: int, requires_age_gate: int, now: float) -> None:
    """Write one offer row, NULL-safely.

    `UNIQUE (work_id, release_id, model, region)` cannot enforce uniqueness while
    `region` is NULL (SQLite treats NULLs as distinct), so the conflict search is
    done by hand instead of relying on the constraint.
    """
    found = conn.execute(
        "SELECT id FROM cat_entitlements WHERE work_id = ? AND release_id IS ?"
        " AND model = ? AND region IS ?",
        (work_id, release_id, model, region)).fetchone()
    if found is not None:
        conn.execute(
            """
            UPDATE cat_entitlements SET price_minor = ?, currency = ?, geo_allow = ?,
                geo_deny = ?, valid_from = ?, valid_until = ?, rental_hours = ?,
                ownership = ?, requires_account = ?, requires_age_gate = ?,
                display_priority = ?, updated_at = ?
            WHERE id = ?
            """,
            (price_minor, currency, geo_allow, geo_deny, valid_from, valid_until,
             rental_hours, ownership, int(requires_account), int(requires_age_gate),
             derive_display_priority(model), now, int(found[0])),
        )
    else:
        conn.execute(
            """
            INSERT INTO cat_entitlements (work_id, release_id, model, display_priority,
                price_minor, currency, region, geo_allow, geo_deny, valid_from, valid_until,
                rental_hours, ownership, requires_account, requires_age_gate, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (work_id, release_id, model, derive_display_priority(model), price_minor,
             currency, region, geo_allow, geo_deny, valid_from, valid_until, rental_hours,
             ownership, int(requires_account), int(requires_age_gate), now),
        )


def set_entitlement(conn, *, work_key: str, model: str, release_label: str = "",
                    region: str = "", price_minor: int = 0, currency: str = "INR",
                    valid_from=None, valid_until=None, rental_hours=None,
                    ownership: str = "permanent", requires_account: int = 0,
                    requires_age_gate: int = 0, geo_allow=None, geo_deny=None,
                    now: float | None = None, commit: bool = True) -> dict:
    """Write a paid/free offer for one work (or one specific print of it).

    The offer is stored twice: as a durable `cat_entitlement_rules` row keyed by
    `work_key` (so it survives every rebuild and is re-applied by `_finalize()`),
    and — when that work is currently projected — straight onto `cat_entitlements`
    so the API serves it without waiting for the next projection. Bumps
    `entitlements_rev` and nothing else.
    """
    ensure_schema(conn)
    model = str(model or "").strip().casefold()
    if model not in _ENTITLEMENT_MODELS:
        raise ValueError(f"unknown entitlement model {model!r}; "
                         f"expected one of {', '.join(_ENTITLEMENT_MODELS)}")
    now = time.time() if now is None else float(now)
    release_label = str(release_label or "")
    region_value = str(region or "")
    conn.execute(
        """
        INSERT INTO cat_entitlement_rules (work_key, release_label, model, price_minor,
            currency, region, geo_allow, geo_deny, valid_from, valid_until, rental_hours,
            ownership, requires_account, requires_age_gate, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(work_key, release_label, model, region) DO UPDATE SET
            price_minor = excluded.price_minor, currency = excluded.currency,
            geo_allow = excluded.geo_allow, geo_deny = excluded.geo_deny,
            valid_from = excluded.valid_from, valid_until = excluded.valid_until,
            rental_hours = excluded.rental_hours, ownership = excluded.ownership,
            requires_account = excluded.requires_account,
            requires_age_gate = excluded.requires_age_gate, updated_at = excluded.updated_at
        """,
        (work_key, release_label, model, int(price_minor or 0), currency or "INR",
         region_value, geo_allow, geo_deny, valid_from, valid_until, rental_hours,
         ownership or "permanent", int(requires_account or 0),
         int(requires_age_gate or 0), now),
    )
    applied = _apply_entitlement_rule(conn, {
        "work_key": work_key, "release_label": release_label, "model": model,
        "price_minor": int(price_minor or 0), "currency": currency or "INR",
        "region": region_value, "geo_allow": geo_allow, "geo_deny": geo_deny,
        "valid_from": valid_from, "valid_until": valid_until,
        "rental_hours": rental_hours, "ownership": ownership or "permanent",
        "requires_account": int(requires_account or 0),
        "requires_age_gate": int(requires_age_gate or 0),
    }, now)
    entitlements_rev = _bump_rev(conn, "entitlements_rev")
    if commit:
        conn.commit()
    return {"work_key": work_key, "model": model, "applied": bool(applied),
            "display_priority": derive_display_priority(model),
            "entitlements_rev": entitlements_rev}


def _rule_target(conn, rule: dict):
    """(work_id, release_id) for one durable rule, or None when nothing matches yet."""
    work = conn.execute("SELECT id FROM cat_works WHERE work_key = ?",
                        (str(rule["work_key"]),)).fetchone()
    if work is None:
        return None
    work_id = int(work[0])
    label = str(rule.get("release_label") or "")
    if not label:
        return work_id, None
    rel = conn.execute(
        "SELECT id FROM cat_releases WHERE work_id = ? AND label = ? ORDER BY id LIMIT 1",
        (work_id, label)).fetchone()
    if rel is None:
        return None
    return work_id, int(rel[0])


def _apply_entitlement_rule(conn, rule: dict, now: float) -> bool:
    target = _rule_target(conn, rule)
    if target is None:
        return False
    work_id, release_id = target
    region = str(rule.get("region") or "") or None
    if str(rule["model"]) != "free" and release_id is None and region is None:
        # A work-level paid offer replaces the projector's automatic free default
        # at the same scope; per-print offers sit alongside it.
        conn.execute(
            "DELETE FROM cat_entitlements WHERE work_id = ? AND model = 'free'"
            " AND release_id IS NULL AND region IS NULL", (work_id,))
    _upsert_entitlement(
        conn, work_id=work_id, release_id=release_id, model=str(rule["model"]),
        price_minor=int(rule.get("price_minor") or 0),
        currency=str(rule.get("currency") or "INR"), region=region,
        geo_allow=rule.get("geo_allow"), geo_deny=rule.get("geo_deny"),
        valid_from=rule.get("valid_from"), valid_until=rule.get("valid_until"),
        rental_hours=rule.get("rental_hours"), ownership=str(rule.get("ownership") or "permanent"),
        requires_account=int(rule.get("requires_account") or 0),
        requires_age_gate=int(rule.get("requires_age_gate") or 0), now=now)
    if release_id is None and str(rule["model"]) != "free":
        conn.execute("UPDATE cat_works SET entitlement_model = ? WHERE id = ?",
                     (str(rule["model"]), work_id))
    return True


def _reapply_entitlement_rules(conn, now: float) -> int:
    """Re-project every durable offer onto the fresh `cat_entitlements` rows.

    Runs inside `_finalize()`, after the automatic free defaults: it does NOT bump
    `entitlements_rev`, because the rebuild already bumped `catalog_rev` and the
    offers themselves have not been edited.
    """
    applied = 0
    for rule in _select_dicts(
            conn, "SELECT * FROM cat_entitlement_rules ORDER BY work_key, release_label, model, region"):
        if _apply_entitlement_rule(conn, rule, now):
            applied += 1
    return applied


# ── Review resolution (S13) ──────────────────────────────────────────────────

def resolve_reviews(conn, *, review_ids=(), kind: str | None = None,
                    work_id: int | None = None, now: float | None = None,
                    commit: bool = True) -> int:
    """Mark queue rows resolved, remember the decision durably, refresh flags.

    The durable copy in `cat_review_resolutions` is keyed by (kind, work_key,
    detail-signature) so the same finding stays settled through every future
    rebuild; after stamping, release/work suspect flags and episode best prints
    are recomputed so a cleared suspect can win `best_release_id` immediately.
    """
    ensure_schema(conn)
    now = time.time() if now is None else float(now)
    ids = [int(i) for i in review_ids or ()]
    clauses, params = [], []
    if ids:
        clauses.append("id IN (%s)" % ",".join("?" * len(ids)))
        params.extend(ids)
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    if work_id is not None:
        clauses.append("work_id = ?")
        params.append(int(work_id))
    if not clauses:
        raise ValueError("resolve_reviews needs review_ids, kind or work_id")
    rows = _select_dicts(
        conn,
        "SELECT id, kind, work_id, release_id, detail FROM cat_review_queue"
        " WHERE resolved_at IS NULL AND " + " AND ".join(clauses) + " ORDER BY id",
        tuple(params))
    count = 0
    for row in rows:
        conn.execute("UPDATE cat_review_queue SET resolved_at = ? WHERE id = ?",
                     (now, int(row["id"])))
        work_key = ""
        if row.get("work_id") is not None:
            found = conn.execute("SELECT work_key FROM cat_works WHERE id = ?",
                                 (int(row["work_id"]),)).fetchone()
            work_key = str(found[0]) if found else ""
        elif row.get("release_id") is not None:
            found = conn.execute(
                """
                SELECT w.work_key FROM cat_releases r
                JOIN cat_works w ON w.id = r.work_id WHERE r.id = ?
                """, (int(row["release_id"]),)).fetchone()
            work_key = str(found[0]) if found else ""
        conn.execute(
            "INSERT OR REPLACE INTO cat_review_resolutions (kind, work_key, signature, resolved_at)"
            " VALUES (?, ?, ?, ?)",
            (str(row["kind"]), work_key, str(row["detail"] or ""), float(now)))
        count += 1
    conn.execute(
        """
        UPDATE cat_releases SET identity_suspect = COALESCE((
            SELECT 1 FROM cat_review_queue q
            WHERE q.release_id = cat_releases.id AND q.resolved_at IS NULL), 0)
        """
    )
    conn.execute(
        """
        UPDATE cat_works SET identity_suspect = COALESCE((
            SELECT 1 FROM cat_review_queue q
            WHERE q.work_id = cat_works.id AND q.resolved_at IS NULL), 0)
        """
    )
    conn.execute(
        """
        UPDATE cat_episodes SET best_release_id = (
            SELECT re.release_id FROM cat_release_episodes re
            JOIN cat_releases r ON r.id = re.release_id
            WHERE re.episode_id = cat_episodes.id
              AND r.coverage_type IN ('single_episode', 'episode_range', 'season_pack')
              AND r.streamable_count > 0 AND r.identity_suspect = 0
            ORDER BY r.quality_score DESC, r.print_version DESC, r.id DESC LIMIT 1
        ) WHERE EXISTS (
            SELECT 1 FROM cat_release_episodes re
            JOIN cat_releases r ON r.id = re.release_id
            WHERE re.episode_id = cat_episodes.id
              AND r.coverage_type IN ('single_episode', 'episode_range', 'season_pack')
              AND r.streamable_count > 0 AND r.identity_suspect = 0
        )
        """
    )
    if commit:
        conn.commit()
    return count


# ── Measured evidence write-back (API_V2.md §6.2, gap G-7) ──────────────────

#: The newest sample's share in the rolling blend — `link_health`'s documented
#: EWMA weight, named here too so the write-back and §6.3 cannot drift apart.
EVIDENCE_EWMA_WEIGHT = 0.4

#: Link ids per read batch. Keeps the `IN (...)` lists bounded on the merged
#: catalog, which is millions of links on a one-CPU VM.
EVIDENCE_BATCH = 500

#: The probe's reader words that are also `cat_links.protocol` words, verbatim.
#: A sniffed `#EXTM3U` or MPEG-DASH body outranks any URL-shape guess, and it
#: outranks the projection's `progressive` default (audit Top-20 #1: manifests
#: declared progressive, Media3 then feeds manifest text to the progressive
#: reader). `embed`/`html_page`/`unusable` deliberately do not appear: they say
#: "not media", which is a kind fact, not a protocol fact, and the projection's
#: own kind already owns that column's answer for pages.
_PROBE_PROTOCOL_WORDS = frozenset({"hls", "dash", "progressive"})

_EVIDENCE_INSERT_SQL = """
INSERT INTO cat_link_evidence (link_id, probed_at, ok, protocol, http_status,
    content_type, size_bytes, latency_ms, speed_mbps, accepts_ranges, error, url)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _link_health():
    """Import the prober lazily, exactly the way `project()` imports the descriptor."""
    try:
        import link_health
    except ImportError:  # pragma: no cover - package-relative fallback
        from Fast_Fetch import link_health  # type: ignore
    return link_health


def _serve_verify():
    """Import the strike/quarantine rule lazily, mirroring `_link_health`.

    `serve_verify` imports `catalog_v2` lazily inside its own functions,
    so this must stay lazy too — a top-level import would close the loop.
    """
    try:
        import serve_verify
    except ImportError:  # pragma: no cover - package-relative fallback
        from Fast_Fetch import serve_verify  # type: ignore
    return serve_verify


def _redact():
    """Lazy sibling import, so the projector stays loadable without the wire layer."""
    try:
        import redact
    except ImportError:  # pragma: no cover - package-relative fallback
        from Fast_Fetch import redact  # type: ignore
    return redact


def _catalog_api():
    """Lazy sibling import, so the projector stays loadable without the read layer.

    `catalog_api` imports `catalog_v2` at module level, so this must stay lazy
    (same pattern as `_redact`): the import resolves at call time, when both
    modules are loaded.
    """
    try:
        import catalog_api
    except ImportError:  # pragma: no cover - package-relative fallback
        from Fast_Fetch import catalog_api  # type: ignore
    return catalog_api


def safe_link_rollup(conn) -> dict | None:
    """The adult-excluded link numbers, read off the `cat_links` rows that exist.

    `project()` and `_refresh_state_rollup()` both stamp these five keys and
    `/api/v1/stats` publishes them, so they have exactly one definition here: the
    projector's state per link, joined to the work that owns it, under the one adult
    rule every public emitter shares (`redact.adult_clause`).

    Reading rows rather than the projector's in-pass counters is not pedantry — a
    scraper that re-emitted one page can put two ledger rows on the same print with
    the same URL, and `INSERT OR IGNORE` keeps one. A counter would publish the
    second as a link the catalog does not have, and the breakdown would no longer add
    up to the total printed next to it.

    Returns `None` when there is no `cat_works` to scope against, which is how a
    caller tells "no projection yet" from "a projection with zero public links".
    """
    if not _has_table(conn, "cat_links") or not _has_table(conn, "cat_works"):
        return None
    by_state: dict[str, int] = {}
    total = resumable = temporary = 0
    for row in conn.execute(
            f"""
            SELECT l.state AS state, COUNT(*) AS n,
                   SUM(CASE WHEN l.resumable = 1 OR l.accepts_ranges = 1
                            THEN 1 ELSE 0 END) AS resumable,
                   SUM(CASE WHEN l.ephemeral = 1 THEN 1 ELSE 0 END) AS ephemeral
              FROM cat_links l JOIN cat_works w ON w.id = l.work_id
             WHERE {_redact().adult_clause("w")}
             GROUP BY l.state"""):
        name = str(row["state"] or "unchecked")
        count = int(row["n"] or 0)
        by_state[name] = by_state.get(name, 0) + count
        total += count
        resumable += int(row["resumable"] or 0)
        temporary += int(row["ephemeral"] or 0)
    return {
        "links_by_state_safe": dict(sorted(by_state.items())),
        "links_safe": total,
        "links_active_safe": int(by_state.get("active", 0) or 0),
        "links_resumable_safe": resumable,
        "links_temporary_safe": temporary,
    }


def _result_to_journal(item) -> dict:
    """One measurement (ProbeResult or dict) -> journal column values.

    `cors_open` is not a journal column (`cat_link_evidence` predates it), so it
    travels in this dict as an extra key and is written straight to `cat_links`.
    """
    lh = _link_health()
    sample = item if isinstance(item, lh.ProbeResult) else lh.evidence_result(
        item if isinstance(item, dict) else dict(item))
    row = item if isinstance(item, dict) else {}
    link_id = row.get("link_id") or row.get("cat_link_id")
    try:
        link_id = int(link_id) if link_id not in (None, "") else None
    except (TypeError, ValueError):
        link_id = None
    checked = float(getattr(sample, "checked_at", 0.0) or row.get("probed_at") or 0.0)
    # `evidence_result()` has to answer with *some* protocol, so a client report that
    # never names one comes back as "unusable". That default is a measurement claim
    # we did not make: keep the journal honest with NULL and let `_blend_link()`
    # treat the sample as a verdict + timings only (see its docstring).
    protocol = str(getattr(sample, "protocol", "") or "")
    if isinstance(item, dict) and not str(row.get("protocol") or "").strip():
        protocol = ""
    return {
        "link_id": link_id,
        "url": str(row.get("url") or getattr(sample, "url", "") or ""),
        "match_urls": [str(value) for value in
                       (getattr(sample, "url", ""), getattr(sample, "redirects_to", ""),
                        row.get("final_url")) if value],
        "probed_at": checked,
        "ok": 1 if getattr(sample, "ok", False) else 0,
        "protocol": protocol,
        "http_status": int(getattr(sample, "http_status", 0) or 0),
        "content_type": str(getattr(sample, "content_type", "") or ""),
        "size_bytes": int(getattr(sample, "size_bytes", 0) or 0),
        "latency_ms": int(getattr(sample, "latency_ms", 0) or 0),
        "speed_mbps": float(getattr(sample, "download_speed_mbps", 0.0) or 0.0),
        "accepts_ranges": 1 if getattr(sample, "accepts_ranges", False) else 0,
        "error": str(getattr(sample, "error", "") or ""),
        "cors_open": bool(getattr(sample, "cors_open", False)),
    }


def _resolve_link_id(conn, values: dict):
    """The `cat_links.id` a measurement belongs to, or None when nothing matches.

    An explicit id wins (that is how `link_state` addresses a row after a rebuild);
    otherwise the probed URL has to name a projected link. We never insert a
    catalog row behind the projector's back — an unknown URL is reported, not created.
    """
    if values.get("link_id") is not None:
        found = conn.execute("SELECT id FROM cat_links WHERE id = ?",
                             (int(values["link_id"]),)).fetchone()
        if found is not None:
            return int(found[0])
    for candidate in values.get("match_urls") or []:
        found = conn.execute(
            "SELECT id FROM cat_links WHERE url = ? OR final_url = ? ORDER BY id DESC LIMIT 1",
            (candidate, candidate)).fetchone()
        if found is not None:
            return int(found[0])
    return None


def _value_differs(old, new) -> bool:
    """Numeric-tolerant inequality, so replaying an unchanged journal is a real no-op.

    NULL is a different fact from a number: a column nobody filled in becoming 0
    or 120 counts as a change, while ``1`` versus ``1.0`` versus ``True`` does not.
    """
    if old is None or new is None:
        return not (old is None and new is None)
    if isinstance(old, bool) or isinstance(new, bool):
        return bool(old) != bool(new)
    if isinstance(old, (int, float)) and isinstance(new, (int, float)):
        return abs(float(old) - float(new)) > 1e-9
    return str(old) != str(new)


def _select_dicts(conn, sql: str, params=()) -> list:
    """``SELECT`` result as plain dicts, whatever the caller's ``row_factory`` is.

    `apply_evidence` reads whole `cat_links` / `cat_link_evidence` rows and must
    work both on a `sqlite3.Row` connection (the projector's own) and on a default
    tuple one (a bare `sqlite3.connect(path)`), so it goes through the cursor
    description instead of assuming either.
    """
    cursor = conn.execute(sql, params)
    names = [column[0] for column in (cursor.description or ())]
    out = []
    for raw in cursor.fetchall():
        if isinstance(raw, dict):
            out.append(dict(raw))
            continue
        values = tuple(raw)
        out.append({name: (values[index] if index < len(values) else None)
                    for index, name in enumerate(names)})
    return out


def _fold_run_is_corroborated(verdicts) -> bool:
    """Is the trailing failure run in `verdicts` proven dead (1-10)?

    Counts only probe-shaped rows — an HTTP status, a measured protocol,
    or a stable error code — so a bare client report ("Playback did not
    start") can never be one of the two failures. The walk itself is
    `serve_verify.strike_state_rows`, the same walk quarantine uses, so
    flip and quarantine can never disagree: 2 HARD or 3 FLAKY failures
    on at least 2 UTC days. `verdicts` arrive oldest-first; the walk
    reads newest-first.
    """
    lh = _link_health()
    sv = _serve_verify()
    shaped = []
    for row in verdicts:
        status = int(_pick_col(row, "http_status", 0) or 0)
        protocol = str(_pick_col(row, "protocol", "") or "")
        error = str(_pick_col(row, "error", "") or "")
        if status or lh.has_measured_protocol(protocol) \
                or lh.is_stable_error_code(error):
            try:
                probed_at = float(_pick_col(row, "probed_at", 0) or 0)
            except (TypeError, ValueError):
                continue
            shaped.append((probed_at, int(_pick_col(row, "ok", 0) or 0),
                           status, error))
    return sv.should_quarantine(
        sv.strike_state_rows(list(reversed(shaped))))


def _blend_link(link, rows, *, weight: float = EVIDENCE_EWMA_WEIGHT, cors_fact=None):
    """Fold one link's ordered evidence journal into the columns to write.

    Pure: it reads nothing from the database and writes nothing. Returns
    ``(values, measured)`` where ``values`` holds only `cat_links` columns and
    ``measured`` says whether the score in it came from `link_health.score_link`.

    The rules, all of them chosen so a replay of an unchanged journal produces
    the same answer:

    * ``state`` is the NEWEST verdict — `active`, or `dead`/`expired` for a
      measured failure (401/403 is token rot, i.e. `expired`) — with the
      1-10 gate: a `dead` verdict only moves state when the trailing
      failure run corroborates it (2 HARD or 3 FLAKY on separate UTC
      days, per `serve_verify.strike_state` + `should_quarantine`). A
      first, uncorroborated failure records everything else (timings,
      facts, rank) but leaves the state alone. A success needs no
      corroboration, and `expired` is exempt. Nothing here looks at a
      sample's age, and nothing touches a link with no verdict in the
      journal, so an old link is never silently marked dead.
    * ``latency_ms`` / ``speed_mbps`` are the EWMA blend of every verdict in the
      journal (`merge_evidence_journal`, newest share ``weight``), and only when
      a sample actually measured them — an unmeasured timing stays NULL instead
      of being faked as 0 (§7.1).
    * the facts a probe observed — ``http_status``, ``content_type``, ``size_bytes``
      and, for a media word, ``protocol`` — come from the newest *probe-shaped*
      row (one that names a protocol),
      whatever its verdict, because they are simply the last thing we saw.
      ``accepts_ranges`` and ``resumable`` (ranges + a file the client can keep)
      come from the row the score is built from, so the two always agree.
      Client reports (`POST /links/{id}/report` appends an `ok` plus a client-side
      latency and no protocol) move timings but cannot invent a protocol, and they
      never switch a link onto the measured scale; a report with no HTTP status,
      no protocol and an unrecognised error earns no state at all — a bare
      client timeout must never kill a link (One Piece S04E92, 2026-12-02).
    * ``rank_score`` is `link_health.score_link` on that blended sample whenever
      the journal holds a probe that agrees with the newest verdict — so a
      measured-dead link scores 0 and drops below every live peer. A link the
      client says works but that has never had a *successful* probe keeps the
      structural prior instead: prior 0..900 and measured 0..1000 are the two
      documented scales of §6.3 and mixing a guess with a measurement is exactly
      the conflation this layer exists to stop.
    """
    lh = _link_health()
    verdicts = [row for row in rows
                if not lh.is_no_verdict(_pick_col(row, "error", "") or "")]
    if not verdicts:
        return {}, False
    newest = verdicts[-1]
    newest_ok = bool(int(_pick_col(newest, "ok", 0) or 0))
    newest_error = str(_pick_col(newest, "error", "") or "")
    probes = [row for row in verdicts if str(_pick_col(row, "protocol", "") or "")]
    probes_ok = [row for row in probes if int(_pick_col(row, "ok", 0) or 0)]
    record = lh.merge_evidence_journal(verdicts, weight=weight)

    values: dict = {}
    state = lh.verdict_state(newest_ok, error=newest_error,
                             http_status=int(_pick_col(newest, "http_status", 0) or 0),
                             protocol=str(_pick_col(newest, "protocol", "") or ""))
    if state:
        if state == "dead" and not _fold_run_is_corroborated(verdicts):
            # 1-10: a single failure never flips state. The failure is
            # recorded — timings, facts and rank all move below — but the
            # state stays whatever it was until a second failure on
            # another day corroborates it. Only this assignment is gated.
            pass
        else:
            values["state"] = state
    if record["latency_ms_ema"]:
        values["latency_ms"] = int(record["latency_ms_ema"])
    if record["speed_mbps_ema"]:
        values["speed_mbps"] = round(float(record["speed_mbps_ema"]), 4)
    if record["last_checked"]:
        values["last_evidence_at"] = float(record["last_checked"])

    if probes:
        observed = probes[-1]
        status = int(_pick_col(observed, "http_status", 0) or 0)
        if status:
            values["http_status"] = status
        content_type = str(_pick_col(observed, "content_type", "") or "")
        if content_type:
            values["content_type"] = content_type
        size_bytes = int(_pick_col(observed, "size_bytes", 0) or 0)
        if size_bytes:
            values["size_bytes"] = size_bytes
        sniffed = str(_pick_col(observed, "protocol", "") or "").strip().lower()
        if sniffed in _PROBE_PROTOCOL_WORDS:
            values["protocol"] = sniffed

    # the sample the score is built from: a probe that matches the newest verdict.
    # A link the client says works but that has never had a successful probe has
    # no measurement to score on, so it keeps the structural prior.
    if newest_ok:
        fact_row = probes_ok[-1] if probes_ok else None
    else:
        fact_row = probes[-1] if probes else None
    cors_open = cors_fact if cors_fact is not None else bool(
        _pick_col(link, "cors_open", 0) or 0)
    if cors_fact is not None:
        values["cors_open"] = 1 if cors_fact else 0

    if fact_row is None:
        # nothing but client reports measured this link: keep the structural prior
        return values, False
    sample = lh.evidence_result(fact_row)
    ranges = _pick_col(fact_row, "accepts_ranges", None)
    if ranges is not None:
        values["accepts_ranges"] = 1 if int(ranges or 0) else 0
    if not newest_ok:
        # the newest verdict failed: the endpoint is not playable right now,
        # whatever an older sample said about its protocol
        sample = dataclasses.replace(sample, ok=False, streamable=False,
                                     downloadable=False, resumable=False,
                                     error=newest_error or sample.error)
    sample = dataclasses.replace(
        sample,
        latency_ms=int(record["latency_ms_ema"] or sample.latency_ms),
        download_speed_mbps=float(record["speed_mbps_ema"] or sample.download_speed_mbps),
        cors_open=cors_open)
    values["resumable"] = 1 if sample.resumable else 0
    values["rank_score"] = lh.score_link(
        sample,
        playback_type=str(_pick_col(link, "playability", "") or ""),
        is_temporary=int(_pick_col(link, "ephemeral", 0) or 0),
        service_tier=int(_pick_col(link, "tier", 2) or 2))
    return values, True


def _refresh_state_rollup(conn, now: float) -> dict:
    """Recompute the coverage counters `project()` writes, after a state change.

    The safe (adult-excluded) mirrors are refreshed here too, not left at whatever
    the last full projection stamped. `/api/v1/stats` publishes both families in one
    response, so a probe writeback that moved `links_by_state` without moving
    `links_by_state_safe` would ship two different snapshots of the same catalog.
    """
    if not _has_table(conn, "cat_projection_meta") or not _has_table(conn, "cat_links"):
        return {}
    by_state = {str(row[0]): int(row[1]) for row in
                conn.execute("SELECT state, COUNT(*) FROM cat_links GROUP BY state")}
    total = sum(by_state.values())
    conn.execute("INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('links_by_state', ?)",
                 (json.dumps(by_state, sort_keys=True),))
    conn.execute("INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES ('link_coverage', ?)",
                 (str(round(by_state.get("active", 0) / total, 4) if total else 0.0),))
    if _has_table(conn, "cat_works"):
        safe = safe_link_rollup(conn) or {}
        for key, value in (
                ("links_by_state_safe",
                 json.dumps(safe.get("links_by_state_safe") or {}, sort_keys=True)),
                ("links_safe", str(safe.get("links_safe", 0))),
                ("links_active_safe", str(safe.get("links_active_safe", 0))),
                ("links_resumable_safe", str(safe.get("links_resumable_safe", 0))),
                ("links_temporary_safe", str(safe.get("links_temporary_safe", 0)))):
            conn.execute(
                "INSERT OR REPLACE INTO cat_projection_meta (key, value) VALUES (?, ?)",
                (key, value))
    return by_state


#: The evidence journal is a rolling window, not an archive: keep the
#: newest 50 rows per link and nothing older than 90 days behind the
#: link's newest sample. The age bound is journal-relative — measured
#: from the link's own newest `probed_at`, not from the wall clock — so
#: a link whose last probe was months ago keeps its history until a new
#: probe arrives, and a fixture journal dated 1970 is never wiped by a
#: run happening today.
EVIDENCE_JOURNAL_MAX_ROWS = 50
EVIDENCE_JOURNAL_MAX_AGE_S = 90 * 86400


def _prune_evidence_journal(conn, link_id, *, max_rows=EVIDENCE_JOURNAL_MAX_ROWS,
                            max_age_s=EVIDENCE_JOURNAL_MAX_AGE_S) -> int:
    """Trim one link's evidence journal to the rolling window.

    Deletes rows older than `max_age_s` behind the link's newest sample
    and anything past the newest `max_rows` rows, oldest first. Returns
    the number of rows deleted. The fold has already read the journal,
    so pruning after it changes nothing the caller just computed.
    """
    newest = conn.execute(
        "SELECT MAX(probed_at) FROM cat_link_evidence WHERE link_id = ?",
        (int(link_id),)).fetchone()[0]
    if newest is None:
        return 0
    cutoff = float(newest) - float(max_age_s)
    cur = conn.execute(
        "DELETE FROM cat_link_evidence WHERE link_id = ? AND probed_at < ?",
        (int(link_id), cutoff))
    pruned = cur.rowcount or 0
    cur = conn.execute(
        "DELETE FROM cat_link_evidence WHERE id IN ("
        " SELECT id FROM cat_link_evidence WHERE link_id = ?"
        " ORDER BY probed_at DESC, id DESC LIMIT -1 OFFSET ?)",
        (int(link_id), int(max_rows)))
    pruned += cur.rowcount or 0
    return pruned


def apply_evidence(conn, results=(), *, link_ids=None, limit=None,
                   weight: float = EVIDENCE_EWMA_WEIGHT, now=None,
                   commit: bool = True) -> dict:
    """Write measured probe truth back onto `cat_links` — no re-projection needed.

    This is the write-back API_V2.md §6.2 and gap G-7 said did not exist: probe
    samples (from `link_health.probe` / `probe_many`, or already journalled in
    `cat_link_evidence`) land on the owning link's own row, so a v2 server can
    publish a *measured* `score_scale` for links it projected hours ago, and
    `/api/v1/stats` liveness stops being a scrape-time guess.

    Args:
        conn: an open connection to a database that already has the `cat_*`
            projection. Nothing is created here except the `url` column on the
            evidence journal (see `_migrate_evidence_journal`).
        results: measurements to append to the journal first — `ProbeResult`
            objects, or dicts shaped like one (an extra ``link_id`` key addresses
            a projected link directly, which survives a rebuild). Empty means
            "apply the evidence we already have", which is what the CLI does and
            what makes this safe to run at any cadence.
        link_ids: restrict the write-back to these `cat_links.id`s.
        limit: at most this many links this call (batched by `EVIDENCE_BATCH`).
        weight: newest sample's EWMA share, forwarded to `merge_health_history`.
        now: wall clock stamped into `health_at` only when something changed.
        commit: False lets a caller fold this into its own transaction.

    Idempotent by construction: every value is re-derived from the whole journal
    for the link, never incremented, and a measurement already in the journal is
    not re-appended (same ``link_id`` + ``probed_at``). Rows are only UPDATEd,
    never deleted — a link that measured dead stays in the catalog with
    `state='dead'` and a score of 0, behind every live peer (Zero Data Loss).
    The journal itself is pruned after each fold to a rolling window (newest
    50 rows per link, nothing older than 90 days behind the link's newest
    sample), so a verdict's evidence stays bounded without losing the run
    the fold just read.

    It also does NOT probe: no socket is opened here. The operator (or a test)
    hands in measurements; `link_state.propagate` remains the only thing that
    knocks on endpoints, and nothing in any HTTP route calls this function.

    Returns counters — including `health_rev`, the value now in
    `cat_projection_meta.health` (§16.2's `health` version group) — so the caller
    can prove what moved.
    """
    if not _has_table(conn, "cat_links"):
        raise ValueError("apply_evidence() needs the cat_* projection; "
                         "run catalog_v2.project() first")
    if not _has_table(conn, "cat_link_evidence"):
        raise ValueError("apply_evidence() needs cat_link_evidence; "
                         "run catalog_v2.project() first")
    clock = time.time() if now is None else float(now)
    _migrate_evidence_journal(conn)
    link_columns = _columns(conn, "cat_links")

    # ── 1. append the supplied measurements (replaying one is a no-op) ──────
    added = 0
    unresolved = 0
    cors_facts: dict[int, tuple] = {}
    touched: list[int] = []
    for item in (results or ()):
        values = _result_to_journal(item)
        link_id = _resolve_link_id(conn, values)
        if link_id is None:
            unresolved += 1
            continue
        seen = conn.execute("SELECT 1 FROM cat_link_evidence"
                            " WHERE link_id = ? AND probed_at = ? LIMIT 1",
                            (link_id, values["probed_at"])).fetchone()
        if seen is None:
            conn.execute(_EVIDENCE_INSERT_SQL,
                         (link_id, values["probed_at"], values["ok"], values["protocol"],
                          values["http_status"], values["content_type"],
                          values["size_bytes"], values["latency_ms"], values["speed_mbps"],
                          values["accepts_ranges"], values["error"] or None,
                          values["url"] or None))
            added += 1
        touched.append(link_id)
        stamp = cors_facts.get(link_id, (-1.0, None))
        if values["probed_at"] >= stamp[0]:
            cors_facts[link_id] = (values["probed_at"], bool(values["cors_open"]))

    # ── 2. who has evidence ────────────────────────────────────────────────
    if link_ids is not None:
        queue = [int(value) for value in link_ids]
    else:
        queue = [int(row[0]) for row in conn.execute(
            "SELECT DISTINCT l.id FROM cat_links l"
            " JOIN cat_link_evidence e ON e.link_id = l.id ORDER BY l.id")]
        for link_id in touched:
            if link_id not in queue:
                queue.append(link_id)
    if limit is not None:
        queue = queue[:max(int(limit), 0)]
    pending: list[int] = []
    for link_id in queue:
        if link_id not in pending:
            pending.append(link_id)
    seen_ids: set[int] = set()
    scanned = updated = measured = repointed = orphaned = 0
    prior_refresh: list[int] = []
    state_changes: dict[str, int] = {}

    # ── 3. fold, batch by batch ────────────────────────────────────────────
    while pending:
        chunk: list[int] = []
        while pending and len(chunk) < EVIDENCE_BATCH:
            link_id = int(pending.pop(0))
            if link_id not in seen_ids:
                seen_ids.add(link_id)
                chunk.append(link_id)
        if not chunk:
            continue
        marks = ",".join("?" * len(chunk))
        links = {int(link["id"]): link for link in _select_dicts(
            conn, f"SELECT * FROM cat_links WHERE id IN ({marks}) ORDER BY id", tuple(chunk))}
        urls: dict[str, int] = {}
        owned: dict[int, set] = {}
        for link_id, row in links.items():
            names = owned.setdefault(link_id, set())
            for key in ("url", "final_url"):
                if row.get(key):
                    value = str(row[key])
                    names.add(value)
                    urls.setdefault(value, link_id)
        url_marks = ",".join("?" * len(urls)) if urls else ""
        rows = _select_dicts(
            conn,
            f"SELECT * FROM cat_link_evidence WHERE link_id IN ({marks})"
            + (f" OR (url IS NOT NULL AND url IN ({url_marks}))" if urls else "")
            + " ORDER BY link_id, probed_at, id",
            tuple(chunk) + tuple(urls))
        buckets: dict[int, list] = {link_id: [] for link_id in links}
        deferred: set[int] = set()
        for row in rows:
            raw_id = row.get("link_id")
            link_id = int(raw_id) if raw_id is not None else None
            url = str(row["url"]) if row.get("url") else ""
            if url and not (link_id is not None and url in owned.get(link_id, ())):
                # the pointer no longer agrees with the URL it was taken against:
                # re-own the sample by the URL, which is the durable half
                owner = urls.get(url)
                if owner is None:
                    # the sample names a link this batch does not hold: look it up
                    found = conn.execute(
                        "SELECT id FROM cat_links WHERE url = ? OR final_url = ?"
                        " ORDER BY id DESC LIMIT 1", (url, url)).fetchone()
                    owner = int(found[0]) if found else None
                    if owner is not None:
                        urls.setdefault(url, owner)
                if owner is None:
                    orphaned += 1         # a sample of a link we do not have
                    continue
                if link_id is not None and owner != link_id:
                    # a rebuild renumbered the links; heal the pointer, never the sample
                    conn.execute("UPDATE cat_link_evidence SET link_id = ? WHERE id = ?",
                                 (owner, int(row["id"])))
                    repointed += 1
                link_id = owner
            if link_id is None:
                orphaned += 1
                continue
            if link_id not in buckets:
                # its journal belongs to another batch: read it all there, not here
                if link_id not in seen_ids:
                    deferred.add(int(link_id))
                else:
                    orphaned += 1
                continue
            buckets[link_id].append(row)
        for value in sorted(deferred - set(links)):
            pending.append(int(value))
        for link_id, journal in buckets.items():
            link = links.get(link_id)
            if link is None or not journal:
                continue
            scanned += 1
            values, is_measured = _blend_link(
                link, journal, weight=weight,
                cors_fact=cors_facts.get(link_id, (None, None))[1])
            if not values:
                continue
            if is_measured:
                measured += 1
            else:
                prior_refresh.append(link_id)
            changes = {key: value for key, value in values.items()
                       if key in link_columns
                       and _value_differs(_pick_col(link, key, None), value)}
            if not changes:
                continue
            if "state" in changes:
                state_changes[changes["state"]] = state_changes.get(changes["state"], 0) + 1
            names = sorted(changes)
            conn.execute(f"UPDATE cat_links SET {', '.join(f'{name} = ?' for name in names)}"
                         f" WHERE id = ?", tuple(changes[name] for name in names) + (link_id,))
            updated += 1

    # ── 3b. prune each folded link's journal to the rolling window ───────
    # After the fold, never before it: the fold reads the whole journal,
    # and the prune only removes what the next fold no longer needs.
    evidence_pruned = 0
    for link_id in sorted(seen_ids):
        evidence_pruned += _prune_evidence_journal(conn, link_id)

    # ── 4. unmeasured links keep the structural prior (§6.3) ───────────────
    if prior_refresh:
        marks = ",".join(str(int(value)) for value in prior_refresh)
        conn.execute(f"UPDATE cat_links SET rank_score = {RANK_SCORE_EXPR}"
                     f" WHERE id IN ({marks})")

    # ── 5. the `health` version group (§16.2) ──────────────────────────────
    journal_rows = int(conn.execute("SELECT COUNT(*) FROM cat_link_evidence").fetchone()[0])
    stored = None
    if _has_table(conn, "cat_projection_meta"):
        row = conn.execute("SELECT value FROM cat_projection_meta WHERE key = 'health'").fetchone()
        stored = str(row[0]) if row and row[0] is not None else None
    health_bumped = updated > 0 or added > 0 or stored != str(journal_rows)
    if health_bumped and _has_table(conn, "cat_projection_meta"):
        conn.execute("INSERT OR REPLACE INTO cat_projection_meta (key, value)"
                     " VALUES ('health', ?)", (str(journal_rows),))
        conn.execute("INSERT OR REPLACE INTO cat_projection_meta (key, value)"
                     " VALUES ('health_at', ?)", (str(clock),))
        _refresh_state_rollup(conn, clock)
    if commit:
        conn.commit()
    return {
        "links_scanned": scanned,
        "links_updated": updated,
        "measured_links": measured,
        "evidence_added": added,
        "evidence_rows": journal_rows,
        "evidence_repointed": repointed,
        "evidence_orphaned": orphaned,
        "evidence_pruned": evidence_pruned,
        "results_unresolved": unresolved,
        "state_changes": state_changes,
        "health_rev": journal_rows,
        "health_bumped": bool(health_bumped),
        "weight": float(weight),
    }


def project_db(db_path: Path, *, rev: int | None = None, verbose: bool = True,
               reset: bool = True) -> dict:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return project(conn, rev=rev, verbose=verbose, reset=reset)
    finally:
        conn.close()


def apply_evidence_db(db_path: Path, *, link_ids=None, limit=None,
                      weight: float = EVIDENCE_EWMA_WEIGHT, verbose: bool = True) -> dict:
    """Fold the evidence already recorded in *db_path* back onto its links.

    Deliberately offline: this opens no socket. It applies the `cat_link_evidence`
    journal the health sweep and the client reports have written; probing stays
    in `link_state.propagate`, which the operator runs on their own schedule on
    this one-CPU box.
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        summary = apply_evidence(conn, (), link_ids=link_ids, limit=limit,
                                 weight=weight)
    finally:
        conn.close()
    if verbose:
        print(f"[✓] evidence applied to {summary['links_updated']} of "
              f"{summary['links_scanned']} links: {summary['measured_links']} measured, "
              f"health rev {summary['health_rev']}", flush=True)
    return summary


def parse_args(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Project the ingest ledger into the catalog v2 tables.")
    parser.add_argument("db", help="Path to a merged catalog database (never a staging DB)")
    parser.add_argument("--rev", type=int, default=None, help="Source revision marker to stamp")
    parser.add_argument("--apply-evidence", action="store_true",
                        help="skip the rebuild and only fold existing cat_link_evidence "
                             "into cat_links (state, EWMA latency/speed, measured "
                             "rank_score, health rev). Never probes the network.")
    parser.add_argument("--link-id", type=int, action="append", default=None,
                        dest="link_ids", help="with --apply-evidence: restrict to these cat_links ids")
    parser.add_argument("--limit", type=int, default=None,
                        help="with --apply-evidence: at most this many links per run")
    parser.add_argument("--ewma-weight", type=float, default=EVIDENCE_EWMA_WEIGHT,
                        help="newest sample's share of the rolling blend (default 0.4)")
    parser.add_argument("--set-entitlement", metavar="WORK_KEY", default=None,
                        help="write an entitlement offer for one work_key and exit")
    parser.add_argument("--model", default="free",
                        help="with --set-entitlement: free|ads|flatrate|rental|purchase")
    parser.add_argument("--price", type=int, default=0,
                        help="with --set-entitlement: price in minor units (default 0)")
    parser.add_argument("--currency", default="INR", help="with --set-entitlement: ISO code")
    parser.add_argument("--region", default="",
                        help="with --set-entitlement: offer region, empty = global")
    parser.add_argument("--release-label", default="",
                        help="with --set-entitlement: bind the offer to one print label")
    parser.add_argument("--rental-hours", type=int, default=None,
                        help="with --set-entitlement: rental window in hours")
    parser.add_argument("--valid-from", type=float, default=None,
                        help="with --set-entitlement: offer start (unix seconds)")
    parser.add_argument("--valid-until", type=float, default=None,
                        help="with --set-entitlement: offer end (unix seconds)")
    parser.add_argument("--ownership", default="permanent",
                        help="with --set-entitlement: permanent|rental|timered")
    parser.add_argument("--requires-account", action="store_true",
                        help="with --set-entitlement: viewer must be signed in")
    parser.add_argument("--requires-age-gate", action="store_true",
                        help="with --set-entitlement: viewer must pass the 18+ gate")
    parser.add_argument("--resolve-review", type=int, action="append", default=None,
                        dest="review_ids", help="mark these cat_review_queue ids resolved and exit")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    db_path = Path(args.db).resolve()
    if args.set_entitlement:
        conn = sqlite3.connect(db_path)
        try:
            summary = set_entitlement(
                conn, work_key=args.set_entitlement, model=args.model,
                release_label=args.release_label, region=args.region,
                price_minor=args.price, currency=args.currency,
                valid_from=args.valid_from, valid_until=args.valid_until,
                rental_hours=args.rental_hours, ownership=args.ownership,
                requires_account=1 if args.requires_account else 0,
                requires_age_gate=1 if args.requires_age_gate else 0)
        finally:
            conn.close()
    elif args.review_ids:
        conn = sqlite3.connect(db_path)
        try:
            count = resolve_reviews(conn, review_ids=args.review_ids)
        finally:
            conn.close()
        summary = {"resolved_reviews": count}
    elif args.apply_evidence:
        summary = apply_evidence_db(db_path, link_ids=args.link_ids, limit=args.limit,
                                    weight=args.ewma_weight)
    else:
        summary = project_db(db_path, rev=args.rev)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
