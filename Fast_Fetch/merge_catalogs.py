#!/usr/bin/env python3
"""
merge_catalogs.py — Merges a dedicated per-site staging database into the unified catalog.

Standard Library only. Zero external pip packages.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.parse
from pathlib import Path

# Add Fast_Fetch directory to sys.path
BASE_DIR = Path(__file__).parent.resolve()
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import fast_fetch
import title_clean_fast as title_clean  # Rust when flagged, else title_clean


def _fmt_size(value) -> str | None:
    """Renders a byte count as the human-readable string the unified catalog stores."""
    if value in (None, ""):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.2f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024
    return None


def _source_family(src_conn: sqlite3.Connection) -> str:
    tables = {r[0] for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "download_sources" in tables:
        return "unified"
    if "sources" in tables:
        return "staging"
    raise ValueError("Source database has neither download_sources nor sources table")


def _pick(row: sqlite3.Row, *names, default=None):
    """Returns the first present column value, tolerating per-site schema drift."""
    keys = row.keys()
    for name in names:
        if name in keys and row[name] is not None:
            return row[name]
    return default


def _post_release_rows(src_conn: sqlite3.Connection, post: sqlite3.Row) -> list[sqlite3.Row]:
    """Fetches a post's releases under either staging linkage (post_id or canonical key)."""
    rcols = {r[1] for r in src_conn.execute("PRAGMA table_info(releases)")}
    if "post_id" in rcols:
        return src_conn.execute(
            "SELECT * FROM releases WHERE post_id = ? ORDER BY id", (post["id"],)).fetchall()
    if "post_canonical_key" in rcols:
        return src_conn.execute(
            "SELECT * FROM releases WHERE post_canonical_key = ? ORDER BY id",
            (post["canonical_key"],)).fetchall()
    return []


def _collect_staging_post(src_conn: sqlite3.Connection, post: sqlite3.Row,
                          default_site: str = "unknown") -> dict:
    """Maps a per-site staging database (posts/releases/sources) onto the unified shape."""
    url = _pick(post, "post_url", "url", default="")
    if not url:
        raw_meta = _pick(post, "raw_meta")
        if raw_meta:
            try:
                url = (json.loads(raw_meta) or {}).get("loc", "")
            except (json.JSONDecodeError, TypeError):
                url = ""
    # A staging database knows which site it holds even when its rows do not;
    # leaving those as "unknown" loses the attribution the API ranks and filters by.
    # A row that names its site keeps it; a row that does not is attributed
    # from the page it scraped (the shared helper — the same rule that files
    # a live ingest), and only a row with neither falls back to the staging
    # file's name. The filename is the weakest evidence: it is how a
    # misnamed staging file would re-label a whole site as 'vegamovies'.
    site = _pick(post, "site", "source_site", default=None)
    site = (str(site).strip().lower() if site else "") or None
    if not site:
        site = fast_fetch.infer_source_site(url) or default_site
    media_type = (_pick(post, "media_type", "content_type", default="movie") or "movie").lower()
    backdrops = _pick(post, "backdrop_url")
    # Dev-cleanup (2026-11-18): no "Unknown" default. A missing language
    # is NULL, not the literal word "Unknown" — the old default is why
    # 62,654 posts carry language "Unknown" (and the same for industry /
    # country below). The API now nulls placeholders at serve time too;
    # this stops new ones being written.
    language = _pick(post, "languages", "language")

    releases = []
    for rel in _post_release_rows(src_conn, post):
        src_rows = src_conn.execute(
            "SELECT * FROM sources WHERE release_id = ? ORDER BY id", (rel["id"],)
        ).fetchall()
        releases.append({
            "release_title": _pick(rel, "label", "release_title"),
            "quality": rel["quality"],
            "codec": rel["codec"],
            "size": _fmt_size(_pick(rel, "size_bytes", "size")),
            "languages": _pick(rel, "audio_languages", "languages"),
            "season": fast_fetch.normalize_season(_pick(rel, "season_number", "season")),
            "episode": fast_fetch.normalize_episode(_pick(rel, "episode_number", "episode")),
            "intermediate_url": _pick(rel, "bridge_url", "intermediate_url"),
            "source_site": site,
            "sources": [
                {
                    "source_name": s["source_name"],
                    "service": s["service"],
                    "resource_id": s["resource_id"],
                    "source_url": s["source_url"],
                    "final_url": s["final_url"],
                    "playback_type": _pick(s, "playback_type", default="url"),
                    "is_temporary": _pick(s, "is_temporary", default=0),
                    "status": _pick(s, "status", default="unverified"),
                }
                for s in src_rows
            ],
        })

    return {
        "url": url,
        "slug": urllib.parse.urlsplit(url).path.strip("/").replace(".html", ""),
        "title": _pick(post, "clean_title", "title", default=""),
        "clean_title": _pick(post, "clean_title", "title", default=""),
        "year": _pick(post, "year"),
        "content_type": "movie" if media_type == "movie" else "series",
        "seasons": _pick(post, "seasons"),
        "poster_url": _pick(post, "poster_url"),
        "backdrop_urls": json.dumps([backdrops]) if backdrops else _pick(post, "backdrop_urls"),
        # A4-F6: a staging value outside the 0–10 scale is a percent or a
        # vote count, not a rating — it is rejected here, at the merge into
        # the catalog, so it can never be filed on a post (moviecok filed
        # "100" on Kesariya@100 and "25" on Dupahiya, which the projector
        # then minted as fake ★ 10.0 / ★ 2.5 work ratings).
        "imdb_rating": title_clean.valid_rating(_pick(post, "rating", "imdb_rating")),
        "genres": _pick(post, "genres"),
        "synopsis": _pick(post, "synopsis"),
        "cast_names": _pick(post, "cast_names"),
        # Wave 0 (2026-11-16): the merge never picked these, so staging
        # metadata in them could never reach the live catalog. Values are
        # carried verbatim; `runtime` is the shared-parser/Cinemeta
        # spelling of the same field. `raw_meta` is stored-only — public
        # paths project through redact.VIEWS, never dict(row).
        "duration": _pick(post, "duration", "runtime"),
        "director": _pick(post, "director"),
        "release_date": _pick(post, "release_date"),
        "raw_meta": _pick(post, "raw_meta"),
        "is_18_plus": _pick(post, "is_18_plus", default=0),
        "is_animated": _pick(post, "is_animated", default=0),
        "source_site": site,
        # Dev-cleanup (2026-11-18): no "Unknown" defaults — see the
        # language note above. 102,877 posts carry country "Unknown" and
        # 103,608 industry "Unknown" because the merge wrote the word
        # when the staging row had nothing.
        "industry": _pick(post, "industry"),
        "country": _pick(post, "country"),
        "language": language,
        "canonical_key": _pick(post, "canonical_key"),
        "tmdb_id": _pick(post, "tmdb_id"),
        "imdb_id": _pick(post, "imdb_id"),
        "releases": releases,
    }


def _collect_unified_post(src_conn: sqlite3.Connection, post: sqlite3.Row) -> dict:
    """Reads a source database that already uses the unified releases/download_sources schema."""
    rel_rows = src_conn.execute(
        "SELECT * FROM releases WHERE post_id = ? ORDER BY id",
        (post["id"],),
    ).fetchall()

    releases = []
    for rel in rel_rows:
        ds_rows = src_conn.execute(
            "SELECT * FROM download_sources WHERE release_id = ?",
            (rel["id"],),
        ).fetchall()
        releases.append({
            "release_title": rel["release_title"],
            "quality": rel["quality"],
            "codec": rel["codec"],
            "size": rel["size"],
            "languages": rel["languages"],
            "season": fast_fetch.normalize_season(rel["season"]),
            "episode": fast_fetch.normalize_episode(rel["episode"]),
            "intermediate_url": rel["intermediate_url"],
            "source_site": rel["source_site"],
            "sources": [
                {
                    "source_name": ds["source_name"],
                    "service": ds["service"],
                    "resource_id": ds["resource_id"],
                    "source_url": ds["source_url"],
                    "final_url": ds["final_url"],
                    "playback_type": ds["playback_type"] if "playback_type" in ds.keys() else "url",
                    "is_temporary": ds["is_temporary"],
                    "status": ds["status"] if "status" in ds.keys() else "unverified",
                }
                for ds in ds_rows
            ],
        })

    return {
        "url": post["url"],
        "slug": post["slug"],
        "title": post["title"],
        "clean_title": post["clean_title"],
        "year": post["year"],
        "content_type": post["content_type"],
        "seasons": post["seasons"],
        "poster_url": post["poster_url"],
        "backdrop_urls": post["backdrop_urls"] if "backdrop_urls" in post.keys() else None,
        "imdb_rating": title_clean.valid_rating(post["imdb_rating"])
        if "imdb_rating" in post.keys() else None,
        "genres": post["genres"] if "genres" in post.keys() else None,
        "synopsis": post["synopsis"] if "synopsis" in post.keys() else None,
        "cast_names": post["cast_names"] if "cast_names" in post.keys() else None,
        # Wave 0 (2026-11-16): same gap as the staging collector — a source
        # already on the unified schema dropped these four on the floor too.
        "duration": post["duration"] if "duration" in post.keys() else None,
        "director": post["director"] if "director" in post.keys() else None,
        "release_date": post["release_date"] if "release_date" in post.keys() else None,
        "raw_meta": post["raw_meta"] if "raw_meta" in post.keys() else None,
        "is_18_plus": post["is_18_plus"],
        "is_animated": post["is_animated"] if "is_animated" in post.keys() else 0,
        "source_site": post["source_site"],
        # Dev-cleanup (2026-11-18): no "Unknown" defaults — see the
        # staging collector above.
        "industry": post["industry"] if "industry" in post.keys() else None,
        "country": post["country"] if "country" in post.keys() else None,
        "language": post["language"] if "language" in post.keys() else None,
        "canonical_key": post["canonical_key"],
        "tmdb_id": post["tmdb_id"],
        "imdb_id": post["imdb_id"],
        "releases": releases,
    }


_SERIES_TYPES = {"series", "complete_season", "ongoing_season"}


def _media_family(content_type) -> str:
    return "series" if str(content_type or "").strip().casefold() in _SERIES_TYPES else "movie"


def _same_media_type(anchor: dict, post_data: dict) -> bool:
    return _media_family(anchor["content_type"]) == _media_family(post_data.get("content_type"))


def _has_episode_evidence(post_data: dict) -> bool:
    """True when the scraped releases carry season/episode structure, whatever the scraper labelled the page."""
    return any(
        str(rel.get("season") or "").strip() or str(rel.get("episode") or "").strip()
        for rel in post_data.get("releases", [])
    )


def _ensure_conflict_table(conn) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS merge_conflicts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_db TEXT,
            url TEXT,
            canonical_key TEXT,
            error TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def reconcile_adult_on_merge(conn, *, apply: bool = True) -> dict[str, int]:
    """Fold every *corroborated* adult exposure the merge has just made reachable.

    A staging vault declares `canonical_key` PRIMARY KEY/UNIQUE, so one database cannot
    hold two rows for one work and a twin cannot be created there. The twin exists only
    after two sites' rows meet in the unified catalog — which makes the merge the one
    moment the work-level adult law can act, and the reason this pass lives here rather
    than in a scraper.

    It is deliberately **not** a raw key-level `MAX`: a flag the shared rule cannot
    re-derive from the row's own text is a review candidate, not warrant to hide every
    row that shares its key (measured 2026-10-30: such a fold would have hidden 407
    mainstream works). Only `fast_fetch.adult_rule_agrees()` sources propagate, and every
    flip is journalled in `adult_fold_journal`, so `backfill_adult_key.py --undo` can
    restore a flag that turns out to have been asserted, not evidenced.

    Reads the whole target ledger once — the same 16.3 s pass measured at 150,799 rows —
    so it belongs to an offline merge, not to a request.
    """
    exposures = fast_fetch.corroborated_adult_exposures(conn)
    # The journal exists after every merge, folded or not. "This merge folded nothing"
    # is a fact an audit has to be able to read as zero rows; a database whose journal
    # table is missing reads as broken, and the next operator cannot tell which.
    conn.execute(fast_fetch.ADULT_FOLD_JOURNAL_DDL)
    folded = 0
    if apply and exposures:
        folded = fast_fetch.apply_corroborated_adult_fold(conn, exposures)
    conn.commit()
    return {
        "exposures_found": len(exposures),
        "adult_rows_folded": folded,
        "adult_exposures_remaining": max(len(exposures) - folded, 0),
    }


def merge_site_db(source_db_path: Path, target_db_path: Path, verbose: bool = True,
                  *, adult_fold: bool = True) -> dict[str, int]:
    """
    Merges all posts, post_sources, releases, and download_sources from source_db into target_db.
    Maintains canonical identity matching across sites.

    With ``adult_fold`` (the default), the corroborated adult reconciliation runs at the
    end of the merge — see `reconcile_adult_on_merge`. Pass ``adult_fold=False`` to merge
    the data without it.
    """
    if not source_db_path.exists():
        raise FileNotFoundError(f"Source database not found: {source_db_path}")

    # Empty-source guard: never merge a 0-byte file or a source with no
    # posts. A 0-byte file is not a database at all (sqlite3 would open it
    # as an empty shell and fail confusingly on the missing posts table),
    # and a source with no posts is a broken/empty scrape, not a successful
    # merge — surfacing it as an error means the fleet driver records it and
    # retries next cycle instead of storing a fingerprint and skipping the
    # site forever. The fleet driver catches this (one site must not abandon
    # the fleet) and records {"error": ...} for the site.
    if source_db_path.stat().st_size == 0:
        raise ValueError(f"Source database is empty (0 bytes): {source_db_path}")

    default_site = "".join(c for c in source_db_path.stem.casefold() if c.isalnum()) or "unknown"

    stats = {
        "posts_merged": 0,
        "posts_created": 0,
        "releases_merged": 0,
        "sources_merged": 0,
        "posts_conflicted": 0,
        "posts_fuzzy_resolved": 0,
        "adult_rows_folded": 0,
        "adult_exposures_remaining": 0,
        "adult_fold_skipped": 0,
    }

    # Ensure target DB is initialized
    fast_fetch.DB_PATH = target_db_path
    fast_fetch.init_db()

    src_conn = sqlite3.connect(source_db_path)
    src_conn.row_factory = sqlite3.Row
    family = _source_family(src_conn)

    try:
        # Fetch all master posts from source DB
        post_cols = {r[1] for r in src_conn.execute("PRAGMA table_info(posts)")}
        if not post_cols:
            raise ValueError(f"Source database has no posts table: {source_db_path}")
        if "id" in post_cols:
            src_posts = src_conn.execute("SELECT * FROM posts ORDER BY id").fetchall()
        else:
            src_posts = src_conn.execute("SELECT rowid AS id, * FROM posts ORDER BY rowid").fetchall()
        total = len(src_posts)
        if total == 0:
            raise ValueError(f"Source database has no posts to merge: {source_db_path}")
        if verbose:
            print(
                f"[*] Found {total} posts in source database {source_db_path.name} "
                f"({family} schema)",
                flush=True,
            )

        key_to_post: dict[str, dict] = {}
        conflicts: list[tuple[str, str, str]] = []
        # Same-work fuzzy resolutions (winner + losers) journalled here, not
        # in conflicts: they attached a post instead of dropping it, so they
        # are counted in posts_fuzzy_resolved, never in posts_conflicted.
        resolved: list[tuple[str, str, str]] = []
        for idx, post in enumerate(src_posts, 1):
            if family == "staging":
                post_data = _collect_staging_post(src_conn, post, default_site)
                sources_pages = []
            else:
                post_data = _collect_unified_post(src_conn, post)
                sources_pages = list(src_conn.execute(
                    "SELECT * FROM post_sources WHERE post_id = ?",
                    (post["id"],),
                ).fetchall())

            # Several staging rows can describe the same title from different pages.
            # Retarget later rows onto the URL that already created the catalog record,
            # otherwise the identity lookup would create siblings and then refuse to merge.
            key = post_data.get("canonical_key")
            original_url = post_data.get("url", "")
            # Provenance stays with the page that was scraped even when the row is
            # retargeted onto an existing catalog record below.
            post_data["origin_url"] = original_url
            anchor = key_to_post.get(key) if key else None
            if anchor is not None and original_url and anchor["url"] != original_url:
                # The same title reached us from several pages (one page per season,
                # one page per episode pack, ...). Retarget onto the URL that already
                # owns the catalog record so the pages collapse into one work and the
                # displaced page is kept as a source page. Never collapse when the two
                # rows disagree about whether this is a movie or a series unless one of
                # them carries real season/episode evidence — guessing wrong here would
                # mis-file a whole film as a season.
                if _same_media_type(anchor, post_data):
                    post_data["url"] = anchor["url"]
                elif anchor["episode_evidence"] or _has_episode_evidence(post_data):
                    post_data["content_type"] = anchor["content_type"]
                    post_data["url"] = anchor["url"]
                if post_data["url"] == anchor["url"]:
                    sources_pages.append({
                        "source_site": post_data["source_site"],
                        "url": original_url,
                        "source_title": post_data["title"],
                        "source_slug": post_data["slug"],
                    })
            elif anchor is None and key:
                key_to_post[key] = {
                    "url": original_url,
                    "content_type": post_data.get("content_type") or "movie",
                    "episode_evidence": _has_episode_evidence(post_data),
                }

            releases = post_data["releases"]

            # The create/merge distinction lives inside save_scraped_data;
            # the returned id is the only witness. A new post always takes
            # an id above every id that existed before the save (INTEGER
            # PRIMARY KEY assigns max+1), while a merge returns an existing
            # id — so the high-water mark read here is what makes
            # posts_created honest (gate caveat 2, 2026-11-13: the summary
            # said 0 while the DB held 999 new MoviesDrive posts).
            with fast_fetch.get_db() as conn:
                max_post_id_before = conn.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM posts").fetchone()[0]

            try:
                target_post_id = fast_fetch.save_scraped_data(
                    post_data,
                    enrich_metadata=False,
                    ensure_db=False,
                )
            except (ValueError, sqlite3.Error) as exc:
                # A resolution recorded inside the failed save never resulted
                # in a merge — discard it so it cannot be mis-attributed to
                # the next post.
                fast_fetch.take_fuzzy_ambiguous_resolutions()
                # One bad identity must not abandon the rest of the site.
                conflicts.append((post_data.get("url", ""), key or "", str(exc)[:300]))
                if verbose:
                    print(f"[!] conflict @ {idx}: {post_data.get('url', '')} — {exc}", flush=True)
                continue

            # A same-work fuzzy ambiguity resolved inside save_scraped_data
            # (winner + losers) is journalled here, not counted as a
            # conflict: the post attached instead of being dropped.
            for _res in fast_fetch.take_fuzzy_ambiguous_resolutions():
                resolved.append((post_data.get("url", ""), key or "", _res["error"]))

            # Record post sources
            with fast_fetch.get_db() as conn:
                for sp in sources_pages:
                    conn.execute(
                        """
                        INSERT INTO post_sources (post_id, source_site, url, source_title, source_slug)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(source_site, url) DO UPDATE SET
                            source_title = COALESCE(excluded.source_title, post_sources.source_title),
                            source_slug = COALESCE(excluded.source_slug, post_sources.source_slug),
                            last_seen_at = CURRENT_TIMESTAMP
                        WHERE post_sources.post_id = excluded.post_id
                        """,
                        (target_post_id, sp["source_site"], sp["url"], sp["source_title"], sp["source_slug"]),
                    )
                conn.commit()

            stats["posts_merged"] += 1
            if target_post_id > max_post_id_before:
                stats["posts_created"] += 1
            stats["releases_merged"] += len(releases)
            stats["sources_merged"] += sum(len(r["sources"]) for r in releases)

            if verbose and (idx % 100 == 0 or idx == total):
                print(f"[{idx}/{total}] Merged: posts={stats['posts_merged']}, releases={stats['releases_merged']}, sources={stats['sources_merged']}", flush=True)

        if conflicts or resolved:
            with fast_fetch.get_db() as conn:
                _ensure_conflict_table(conn)
                for url, key, err in conflicts:
                    conn.execute(
                        "INSERT INTO merge_conflicts (source_db, url, canonical_key, error) VALUES (?, ?, ?, ?)",
                        (str(source_db_path), url, key, err),
                    )
                # Resolved ambiguities go in the same audit table with their
                # own error prefix, so the choice stays greppable — but they
                # are NOT conflicts: the post attached instead of dropping.
                for url, key, err in resolved:
                    conn.execute(
                        "INSERT INTO merge_conflicts (source_db, url, canonical_key, error) VALUES (?, ?, ?, ?)",
                        (str(source_db_path), url, key, err),
                    )
                conn.commit()
        stats["posts_conflicted"] = len(conflicts)
        stats["posts_fuzzy_resolved"] = len(resolved)
        if verbose and conflicts:
            print(f"[!] {len(conflicts)} identity conflict(s) recorded in merge_conflicts", flush=True)
        if verbose and resolved:
            print(f"[i] {len(resolved)} ambiguous fuzzy match(es) resolved to a same-work winner", flush=True)

        if adult_fold:
            with fast_fetch.get_db() as conn:
                folded = reconcile_adult_on_merge(conn)
            stats["adult_rows_folded"] = folded["adult_rows_folded"]
            stats["adult_exposures_remaining"] = folded["adult_exposures_remaining"]
            if verbose:
                print(f"[i] adult reconciliation: {folded['exposures_found']} corroborated "
                      f"exposure(s) reached, {folded['adult_rows_folded']} row(s) folded"
                      + (f", {folded['adult_exposures_remaining']} left (already flagged "
                         f"elsewhere)" if folded["adult_exposures_remaining"] else ""),
                      flush=True)
        else:
            # "I looked and folded nothing" and "I was told not to look" are different
            # facts, and the stats have to carry both — plus an auditable empty journal,
            # because a missing table is indistinguishable from a broken one.
            with fast_fetch.get_db() as conn:
                conn.execute(fast_fetch.ADULT_FOLD_JOURNAL_DDL)
            stats["adult_fold_skipped"] = 1
            if verbose:
                print("[i] adult reconciliation skipped (--no-adult-fold): "
                      "no exposure count was taken", flush=True)

    finally:
        src_conn.close()

    return stats


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Merge per-site staging database into unified catalog.")
    parser.add_argument("source_db", help="Path to per-site source database (e.g., multimovies.db)")
    parser.add_argument(
        "--target-db",
        default=None,
        help="Path to unified catalog target database (defaults to Fast_Fetch/fast_fetch.db)",
    )
    parser.add_argument(
        "--no-adult-fold",
        action="store_true",
        help="merge the rows without the corroborated adult reconciliation this merge "
             "otherwise runs (the fold is journalled; `backfill_adult_key.py --undo` "
             "reverses it)",
    )
    return parser.parse_args(argv)


def main():
    args = parse_args()
    source_path = Path(args.source_db).resolve()
    target_path = Path(args.target_db or os.environ.get("RADD_DB_PATH") or (BASE_DIR / "fast_fetch.db")).resolve()
    print(f"[*] Merging {source_path} -> {target_path}", flush=True)
    stats = merge_site_db(source_path, target_path, verbose=True,
                          adult_fold=not args.no_adult_fold)
    print(f"[✓] Merge complete! Summary: {stats}", flush=True)


if __name__ == "__main__":
    main()
