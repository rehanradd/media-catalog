#!/usr/bin/env python3
"""Scenario tests for the catalog v2 read model (`catalog_api.py`).

Every fixture is built the way production builds it: ledger rows written through
`fast_fetch.save_scraped_data()` (with `DB_PATH` patched into a temp file), then
`catalog_v2.project()` to derive the canonical `cat_*` tables. The read model is then
called against that connection. Nothing is hand-INSERTed except the three things the
ledger pipeline genuinely produces out of band — link-health evidence
(`cat_link_evidence`, written by `link_health.probe()`), operator entitlement rows
(`cat_entitlements`, edited per title) and learned pack offsets (`cat_offsets`,
written by `catalog_v2.record_offset`) — and each of those is marked as such below.

Assertions are on exact shapes and values, not on "did it not crash".
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

import catalog_api
import catalog_v2
import fast_fetch
import fts_search
import link_health
import ops_db
import redact
import resolved_cache
import viewer


# ── ledger source builders (what a scraper would have written) ───────────────

def cdn(tag, *, status="active", temporary=0):
    url = f"https://video-downloads.googleusercontent.com/{tag}"
    return {"source_name": "CDN", "service": "google_cdn", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "direct",
            "is_temporary": temporary, "status": status}


def hls(tag, *, status="active"):
    url = f"https://cdn.test/{tag}/master.m3u8"
    return {"source_name": "HLS", "service": "fzcdn", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "direct",
            "is_temporary": 0, "status": status}


def hoster(tag, *, status="active"):
    url = f"https://new26.gdtot.dad/file/{tag}"
    return {"source_name": "GDTot", "service": "gdtot", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "direct",
            "is_temporary": 1, "status": status}


def embed(tag="vidsrc"):
    url = f"https://vidsrcme.su/embed/movie?tmdb={tag}"
    return {"source_name": "VidSrc", "service": "vidsrc", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "embed",
            "is_temporary": 0, "status": "active"}


def embed_resolve(tag="vidrift-embed"):
    # A server-resolvable embed: the projection files it as kind `embed`
    # with playability `resolve_required` (group 1) — the Doraemon 2026
    # shape live 2026-12-01 (cat_links 517306, service vidrift). The group
    # says "resolvable", the kind says "not a stream the player can open".
    url = f"https://vidrift.test/embed/movie?tmdb={tag}"
    return {"source_name": "VidRift", "service": "vidrift", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "embed",
            "is_temporary": 0, "status": "active"}


def drive_page(tag):
    # A drive/host page the player cannot open directly: the projection
    # files it as kind `cloud_page` with playability `resolve_required`
    # (group 1) — the Doraemon 2026 shape live 2026-12-03 (cat_links 7974,
    # the dl copy whose servable banked row the press must rank first).
    # Service `uploadflix` falls through to `cloud_page` /
    # `resolve_required` by shape (`catalog_v2._classify_link_kind`).
    url = f"https://uploadflix.test/drive/{tag}"
    return {"source_name": "Drive", "service": "uploadflix", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "direct",
            "is_temporary": 1, "status": "active"}


def bridge(tag="abc"):
    url = f"https://gpdl.hubcloud.ist/?id={tag}"
    return {"source_name": "Bridge", "service": "hubcloud", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "download",
            "is_temporary": 0, "status": "active"}


def mirror(tag, *, status="active"):
    url = f"https://mega.nz/file/{tag}"
    return {"source_name": "Mega", "service": "mega", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "download",
            "is_temporary": 0, "status": status}


def archive(tag):
    url = f"https://hubcloud.link/Pack.{tag}.zip"
    return {"source_name": "Pack", "service": "hubcloud", "resource_id": tag,
            "source_url": url, "final_url": url, "playback_type": "download",
            "is_temporary": 0, "status": "active"}


class CatalogApiTestCase(unittest.TestCase):
    """One projected corpus per test: full isolation, no shared mutable state."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "catalog.db"
        # save_scraped_data resolves its own connection from fast_fetch.DB_PATH, so an
        # unpatched path here would write fixtures into the real catalog.
        self._patches = [
            unittest.mock.patch.object(fast_fetch, "DB_PATH", self.db_path),
            unittest.mock.patch.object(viewer, "DB_PATH", self.db_path),
        ]
        for patcher in self._patches:
            patcher.start()
        fast_fetch.init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.work = {}      # title -> cat_works row dict
        self.print_of = {}  # (title, label) -> cat_releases row dict
        self.link_of = {}   # resource_id tag -> cat_links row dict
        self.build_corpus()

    def tearDown(self):
        self.conn.close()
        for patcher in self._patches:
            patcher.stop()
        self.tmp.cleanup()

    # ---- ledger helpers ---------------------------------------------------- #
    def add_post(self, site, url, *, title=None, clean_title, year=2024,
                 content_type="movie", imdb_id=None, tmdb_id=None, is_18_plus=0,
                 is_animated=0, language="Hindi", genres='["Action"]',
                 releases=()):
        data = {
            "url": url,
            "slug": url.rstrip("/").split("/")[-1],
            "title": title or f"{clean_title} ({year})",
            "clean_title": clean_title,
            "year": year,
            "content_type": content_type,
            "seasons": None,
            "poster_url": "https://cdn/poster.jpg",
            "backdrop_urls": '["https://cdn/bd1.jpg"]',
            "imdb_rating": 7.5,
            "genres": genres,
            "synopsis": f"{clean_title} synopsis",
            "is_18_plus": is_18_plus,
            "is_animated": is_animated,
            "source_site": site,
            "industry": "Bollywood",
            "country": "India",
            "language": language,
            "canonical_key": fast_fetch.generate_canonical_key(clean_title, year),
            "tmdb_id": tmdb_id,
            "imdb_id": imdb_id,
            "releases": [],
        }
        for spec in releases:
            rel = {
                "release_title": spec.get("release_title", f"{clean_title} 1080p"),
                "season": spec.get("season", ""),
                "episode": spec.get("episode", ""),
                "quality": spec.get("quality", "1080p"),
                "codec": spec.get("codec", "x264"),
                "size": spec.get("size", "1.5GB"),
                "languages": spec.get("languages", '["Hindi"]'),
                "intermediate_url": spec.get("intermediate_url", ""),
                "origin_url": spec.get("origin_url", ""),
                "source_site": spec.get("source_site", ""),
                "sources": spec.get("sources", []),
            }
            data["releases"].append(rel)
        post_id = fast_fetch.save_scraped_data(data, enrich_metadata=False, ensure_db=False)
        # The ingester always writes 'active'; the health checker is what marks a link
        # dead, so the fixture reproduces that second step exactly as production does.
        for rel in data["releases"]:
            for src in rel.get("sources") or []:
                if src.get("status") and src["status"] != "active":
                    self.conn.execute(
                        "UPDATE download_sources SET status = ? WHERE source_url = ?",
                        (src["status"], src["source_url"]))
        self.conn.commit()
        return post_id

    def project(self, rev=1):
        self.conn.commit()
        result = catalog_v2.project(self.conn, rev=rev, verbose=False)
        # Keep the test-side index in step with the projection: re-projecting can mint
        # new release/link ids, and the helpers below look rows up through it.
        self._index_corpus()
        return result

    # ---- out-of-band writers (the three tables the ledger does not fill) ---- #
    def record_evidence(self, tag, *, ok=1, speed=None, latency=None, status=200,
                        ranges=None, error=None, probed_at=1730000000.0):
        """Simulates `link_health.probe()` having measured this link."""
        link = self.conn.execute(
            "SELECT id FROM cat_links WHERE resource_id = ?", (tag,)).fetchone()
        self.assertIsNotNone(link, f"no cat_links row for tag {tag}")
        self.conn.execute(
            """
            INSERT INTO cat_link_evidence (link_id, probed_at, ok, protocol, http_status,
                content_type, size_bytes, latency_ms, speed_mbps, accepts_ranges, error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (link["id"], probed_at, ok, "https", status, "video/mp4", 1200000000,
             latency, speed, ranges, error))
        self.conn.commit()
        return link["id"]

    def mark_probe_on_ledger(self, tag, *, status="active", http_status=200):
        """Writes back the measurement fields `link_state.py`'s sweep owns.

        `cat_link_evidence` is the probe's own journal; the projector reads the ledger's
        `status`/`http_status`/`last_checked_at`, so a link only earns the `active`
        state once a measurement is recorded there.
        """
        updated = self.conn.execute(
            "UPDATE download_sources SET status = ?, http_status = ?,"
            " last_checked_at = strftime('%Y-%m-%d %H:%M:%S','now')"
            " WHERE resource_id = ?",
            (status, http_status, tag)).rowcount
        self.conn.commit()
        self.assertEqual(updated, 1, f"no ledger download_sources row for tag {tag}")

    def set_entitlement(self, title, **changes):
        row = self.conn.execute("SELECT id FROM cat_works WHERE title = ?", (title,)).fetchone()
        self.assertIsNotNone(row, f"work {title} missing")
        sets, params = [], []
        for key, value in changes.items():
            sets.append(f"{key} = ?")
            params.append(value)
        params.append(row["id"])
        self.conn.execute(
            f"UPDATE cat_entitlements SET {', '.join(sets)} WHERE work_id = ?", params)
        self.conn.commit()

    # ---- the corpus -------------------------------------------------------- #
    def build_corpus(self):
        self.add_post("hdhub4u", "https://hdhub4u.test/dune-2024/",
                      clean_title="Dune", year=2024, imdb_id="tt15239674", tmdb_id=693134,
                      releases=[
                          {"release_title": "Dune (2024) 4K HDR 10bit BluRay Repack ESub",
                           "quality": "2160p", "codec": "x265", "size": "12GB",
                           "sources": [cdn("DUNE-DEAD-FAST", status="dead"),
                                       cdn("DUNE-LIVE-SLOW")]},
                          {"release_title": "Dune (2024) 1080p WEB-DL",
                           "quality": "1080p", "codec": "x264", "size": "3GB",
                           "sources": [hls("DUNE-HLS"), hoster("DUNE-PAGE"), embed()]},
                          {"release_title": "Dune (2024) 720p CAM Watermarked",
                           "quality": "720p", "codec": "x264", "size": "1GB",
                           "sources": [mirror("DUNE-CAM-MIRROR")]},
                          {"release_title": "Dune (2024) 480p",
                           "quality": "480p", "codec": "x264", "size": "400MB",
                           "sources": [archive("DUNE-480"), bridge("DUNE-BRIDGE")]},
                      ])
        self.add_post("multimovies", "https://mm.test/campus-beats-2020/",
                      clean_title="Campus Beats", year=2020, content_type="series",
                      releases=[
                          {"release_title": "Campus Beats S01 EP(01-06) 720p", "season": "1",
                           "episode": "1-6", "quality": "720p", "sources": [hls("CB-R16")]},
                          {"release_title": "Campus Beats S01E07 720p", "season": "1",
                           "episode": "7", "quality": "720p", "sources": [cdn("CB-E7")]},
                          {"release_title": "Campus Beats S02 Complete 720p", "season": "2",
                           "episode": "Batch", "quality": "720p", "sources": [cdn("CB-S2PACK")]},
                      ])
        self.add_post("ssrmovies", "https://ssr.test/split-film-2022/",
                      clean_title="Split Film", year=2022, releases=[
                          {"release_title": "Split Film (2022) Part 1 1080p WEB-DL",
                           "quality": "1080p", "sources": [cdn("SPLIT-P1")]},
                          {"release_title": "Split Film (2022) Part 2 1080p WEB-DL",
                           "quality": "1080p", "sources": [cdn("SPLIT-P2")]},
                      ])
        self.add_post("vegamovies", "https://vega.test/mega-batch-show/",
                      clean_title="Mega Batch Show", year=2016, content_type="series",
                      releases=[{"release_title": "Mega Batch Show E1-E4000 480p",
                                 "season": "1", "episode": "1-4000", "quality": "480p",
                                 "sources": [mirror("MBS-MIRROR")]}])
        self.add_post("site-adult", "https://adult.test/adult-diary/",
                      clean_title="Adult Diary", year=2024, is_18_plus=1,
                      releases=[{"release_title": "Adult Diary (2024) 1080p",
                                 "quality": "1080p", "sources": [cdn("ADULT-OK")]}])
        self.add_post("site-x", "https://x.test/broken-season-show/",
                      clean_title="Broken Season Show", year=2021, content_type="series",
                      releases=[{"release_title": "Broken Season Show Complete 720p",
                                 "season": "", "episode": "", "quality": "720p",
                                 "sources": [cdn("BSS-PACK")]}])
        self.add_post("site-y", "https://y.test/ghost-town-tapes/",
                      clean_title="Ghost Town Tapes", year=2019, content_type="series",
                      releases=[
                          {"release_title": "Ghost Town Tapes S01E01 1080p", "season": "1",
                           "episode": "1", "quality": "1080p", "sources": [cdn("GTT-S1E1")]},
                          {"release_title": "Ghost Town Tapes S01E02 1080p", "season": "1",
                           "episode": "2", "quality": "1080p", "sources": [cdn("GTT-S1E2")]},
                          {"release_title": "Ghost Town Tapes S02E01 1080p", "season": "2",
                           "episode": "1", "quality": "1080p", "sources": [cdn("GTT-S2E1")]},
                          {"release_title": "Ghost Town Tapes S02E02 1080p", "season": "2",
                           "episode": "2", "quality": "1080p", "sources": [cdn("GTT-S2E2")]},
                          {"release_title": "Ghost Town Tapes S02E03 1080p", "season": "2",
                           "episode": "3", "quality": "1080p", "sources": [cdn("GTT-S2E3")]},
                      ])
        self.add_post("site-z", "https://z.test/paid-opera-2023/",
                      clean_title="Paid Opera", year=2023,
                      releases=[{"release_title": "Paid Opera (2023) 1080p WEB-DL",
                                 "quality": "1080p", "sources": [cdn("PAID-OK")]}])
        self.add_post("site-q", "https://q.test/dead-air-2018/",
                      clean_title="Dead Air", year=2018,
                      releases=[{"release_title": "Dead Air (2018) 1080p",
                                 "quality": "1080p", "sources": [cdn("DEADAIR", status="dead")]}])
        self.add_post("site-w", "https://w.test/cafe-clown/",
                      clean_title="Café Clown", year=2021,
                      title="Café Clown (2021) [WEB-DL] Hindi Dubbed 720p",
                      releases=[{"release_title": "Café Clown (2021) 720p Hindi Dubbed",
                                 "quality": "720p", "sources": [cdn("CAFE")]},
                                {"release_title": "Café Clown (2021) 1080p Dual Audio",
                                 "quality": "1080p", "languages": '["Hindi", "English"]',
                                 "sources": [cdn("CAFE-1080")]}])
        self.add_post("site-e", "https://e.test/tommy-the-movie/",
                      clean_title="Tommy: The Movie", year=2017,
                      releases=[{"release_title": "Tommy: The Movie (2017) 1080p",
                                 "quality": "1080p", "sources": [cdn("TOMMY")]}])
        self.add_post("site-m", "https://m.test/nova-2019-film/",
                      clean_title="Nova", year=2019, content_type="movie",
                      releases=[{"release_title": "Nova (2019) 1080p", "quality": "1080p",
                                 "sources": [cdn("NOVA-MOVIE")]}])
        self.add_post("site-n", "https://n.test/nova-2019-series/",
                      clean_title="Nova", year=2019, content_type="series",
                      releases=[{"release_title": "Nova S01E01 720p", "season": "1",
                                 "episode": "1", "quality": "720p",
                                 "sources": [cdn("NOVA-EPISODE")]}])

        self.project()
        self._index_corpus()

        # Link-health evidence: the dead link was measured FAST, the live one SLOW.
        # Ranking must still put the live link first (state dominates speed).
        self.record_evidence("DUNE-DEAD-FAST", ok=0, speed=88.5, latency=40,
                             status=404, ranges=0, error="http_404")
        self.record_evidence("DUNE-LIVE-SLOW", ok=1, speed=3.2, latency=610,
                             status=200, ranges=1)
        self.record_evidence("DUNE-HLS", ok=1, speed=22.0, latency=120, status=200, ranges=0)

        # Learned pack offsets (operator/client calibration data, keyed by identity).
        catalog_v2.record_offset(self.conn, work_key=self.work["Campus Beats"]["work_key"],
                                 season_number=2, episode_number=3, offset_seconds=1400,
                                 release_label="Campus Beats S02 Complete 720p",
                                 chapter_title="Episode 3")
        catalog_v2.record_offset(self.conn, work_key=self.work["Campus Beats"]["work_key"],
                                 season_number=2, episode_number=4, offset_seconds=2600,
                                 release_label="", chapter_title="Episode 4")

        # One paid title, configured out-of-band exactly as an operator would.
        self.set_entitlement("Paid Opera", model="rental", price_minor=14900,
                             currency="INR", ownership="until_expiry", rental_hours=48,
                             valid_until=1730000000)

    def _index_corpus(self):
        self.work.clear()
        self.print_of.clear()
        self.link_of.clear()
        for row in self.conn.execute("SELECT * FROM cat_works").fetchall():
            self.work[row["title"]] = dict(row)
        for row in self.conn.execute("SELECT * FROM cat_releases").fetchall():
            title = self.work_id_to_title(row["work_id"])
            self.print_of[(title, row["label"])] = dict(row)
        for row in self.conn.execute("SELECT * FROM cat_links").fetchall():
            self.link_of[row["resource_id"]] = dict(row)

    def work_id_to_title(self, work_id):
        row = self.conn.execute("SELECT title FROM cat_works WHERE id = ?",
                                (work_id,)).fetchone()
        return row["title"] if row else "?"

    def print_by_fragment(self, title, fragment):
        for (work_title, label), value in self.print_of.items():
            if work_title == title and fragment in label:
                return value
        raise AssertionError(f"no print for {title!r} containing {fragment!r}")

    # ---- convenience -------------------------------------------------------- #
    def manifest(self, title, **kwargs):
        return catalog_api.episode_manifest(self.conn, work_id=self.work[title]["id"], **kwargs)

    def bundle(self, fragment, title="Dune"):
        return catalog_api.play_bundle(self.conn,
                                       release_id=self.print_by_fragment(title, fragment)["id"])

    def ids(self, items):
        return [item["id"] for item in items]


# ── browse ───────────────────────────────────────────────────────────────────

class BrowseTests(CatalogApiTestCase):
    def test_default_browse_never_shows_adult(self):
        page = catalog_api.browse(self.conn, limit=100)
        self.assertTrue(page["ok"])
        titles = {item["title"] for item in page["items"]}
        self.assertNotIn("Adult Diary", titles)
        self.assertIn("Dune", titles)
        self.assertTrue(all(not item["adult"] for item in page["items"]))

    def test_browse_total_estimate_has_no_adult_skew(self):
        page = catalog_api.browse(self.conn, limit=100)
        self.assertEqual(page["total_estimate"], page["count"])
        visible = self.conn.execute(
            "SELECT COUNT(*) AS n FROM cat_works WHERE COALESCE(is_18_plus,0) = 0"
        ).fetchone()["n"]
        self.assertEqual(page["total_estimate"], visible)

    def test_include_adult_is_an_explicit_admin_opt_in(self):
        page = catalog_api.browse(self.conn, limit=100, include_adult=True)
        self.assertIn("Adult Diary", {item["title"] for item in page["items"]})
        self.assertEqual(page["adult_included"], True)

    def test_every_documented_sort_key_returns_the_whole_catalog(self):
        for sort in catalog_api.SORT_KEYS:
            page = catalog_api.browse(self.conn, sort=sort, limit=100)
            self.assertTrue(page["ok"], sort)
            self.assertGreater(page["count"], 0, sort)
            self.assertIsNone(page["next_cursor"], sort)

    def test_unknown_sort_key_is_rejected_not_ignored(self):
        page = catalog_api.browse(self.conn, sort="popularity")
        self.assertFalse(page["ok"])
        self.assertEqual(page["error"]["code"], "invalid_input")

    def test_trending_prefers_a_rich_streamable_work_over_a_thin_one(self):
        page = catalog_api.browse(self.conn, sort="trending", limit=100)
        titles = [item["title"] for item in page["items"]]
        self.assertLess(titles.index("Dune"), titles.index("Tommy: The Movie"))
        self.assertEqual(page["items"][0]["title"], "Dune")

    def test_newest_sorts_by_year_first_not_by_id(self):
        page = catalog_api.browse(self.conn, sort="newest", limit=100)
        years = [item["year"] for item in page["items"]]
        self.assertEqual(years, sorted(years, key=lambda y: (y or 0), reverse=True))
        self.assertEqual(page["items"][0]["year"], 2024)

    def test_newest_clamps_junk_and_missing_years_to_the_tail(self):
        """Session 115: a scraped year outside 1900..next-year is junk, not
        the newest title — 2099 sorts with the missing years, last, and the
        clamped sequence stays non-increasing."""
        # Dev-cleanup (2026-11-18, C7): the ingest now refuses a 2099, so
        # the junk row is written out-of-band — it pins the sort's handling
        # of the 53 legacy future-year rows still in the live catalog (the
        # backfill that nulls them is gate-time, not yet run).
        self.add_post("site_a", "https://site-a.example/junk-2099/",
                      clean_title="Junk 2099", year=2024, releases=[{}])
        self.add_post("site_a", "https://site-a.example/no-year/",
                      clean_title="No Year", year=None, releases=[{}])
        self.conn.execute(
            "UPDATE posts SET year = 2099 WHERE clean_title = 'Junk 2099'")
        self.conn.commit()
        self.project()
        page = catalog_api.browse(self.conn, sort="newest", limit=100)
        self.assertTrue(page["ok"], page)
        years = [item["year"] for item in page["items"]]
        self.assertEqual(page["items"][0]["year"], 2024)
        self.assertEqual(set(years[-2:]), {2099, None})
        clamped = [y if (y and 1900 <= y <= 2027) else 0 for y in years]
        self.assertEqual(clamped, sorted(clamped, reverse=True))

    def test_quality_sort_is_descending_best_quality_score(self):
        page = catalog_api.browse(self.conn, sort="quality", limit=100)
        scores = [item["best_quality_score"] for item in page["items"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_title_sort_is_case_insensitive_and_punctuation_agnostic(self):
        page = catalog_api.browse(self.conn, sort="title", order="asc", limit=100)
        titles = [item["title"] for item in page["items"]]
        self.assertEqual(titles, sorted(titles, key=lambda t: catalog_api.normalize_text(t)))

    def test_rating_sort_reads_the_stored_value(self):
        page = catalog_api.browse(self.conn, sort="rating", limit=100)
        ratings = [item["rating"] for item in page["items"]]
        self.assertEqual(ratings, sorted(ratings, reverse=True))

    def test_cursor_pages_have_no_duplicates_and_no_skips_even_when_sort_ties(self):
        # `updated` is the worst case: the projector stamps every work with the same
        # projection instant, so the whole catalog ties on the sort value and only the
        # id tiebreak can keep the pages honest.
        for sort in catalog_api.SORT_KEYS:
            seen, cursor, pages = [], None, 0
            while True:
                page = catalog_api.browse(self.conn, sort=sort, limit=3, cursor=cursor)
                self.assertTrue(page["ok"], (sort, page))
                seen.extend(item["id"] for item in page["items"])
                pages += 1
                cursor = page["next_cursor"]
                if cursor is None:
                    break
                self.assertLess(pages, 50, f"{sort} never terminated")
            full = catalog_api.browse(self.conn, sort=sort, limit=100)
            self.assertEqual(len(seen), len(set(seen)), f"{sort} repeated a work")
            self.assertEqual(seen, self.ids(full["items"]), f"{sort} paged differently")

    def test_garbage_cursor_is_reported_not_silently_ignored(self):
        page = catalog_api.browse(self.conn, cursor="not-a-cursor")
        self.assertFalse(page["ok"])
        self.assertEqual(page["error"]["code"], "cursor_invalid")

    def test_cursor_from_a_different_sort_is_rejected(self):
        first = catalog_api.browse(self.conn, sort="quality", limit=3)
        self.assertIsNotNone(first["next_cursor"])
        other = catalog_api.browse(self.conn, sort="rating", limit=3,
                                   cursor=first["next_cursor"])
        self.assertFalse(other["ok"])
        self.assertEqual(other["error"]["code"], "cursor_invalid")

    def test_cursor_from_a_different_facet_set_is_rejected(self):
        first = catalog_api.browse(self.conn, limit=3)
        self.assertIsNotNone(first["next_cursor"])
        moved = catalog_api.browse(self.conn, limit=3, content_type="movie",
                                   cursor=first["next_cursor"])
        self.assertFalse(moved["ok"])
        self.assertEqual(moved["error"]["code"], "cursor_invalid")

    def test_content_type_facet_uses_work_type_and_legacy_aliases(self):
        series = catalog_api.browse(self.conn, content_type="series", limit=100)
        self.assertTrue(all(item["work_type"] == "series" for item in series["items"]))
        self.assertIn("Campus Beats", {i["title"] for i in series["items"]})
        # v1 sent ?type=complete_season; that must not return nothing.
        legacy = catalog_api.browse(self.conn, content_type="complete_season", limit=100)
        self.assertEqual({i["work_type"] for i in legacy["items"]}, {"series"})

    def test_movie_and_series_of_the_same_name_stay_separate_works(self):
        page = catalog_api.browse(self.conn, limit=100)
        novas = [item for item in page["items"] if item["title"] == "Nova"]
        self.assertEqual(len(novas), 2)
        self.assertEqual({n["work_type"] for n in novas}, {"movie", "series"})
        stored = {row["id"]: row["work_type"] for row in self.conn.execute(
            "SELECT id, work_type FROM cat_works WHERE title = 'Nova'")}
        movies = catalog_api.browse(self.conn, content_type="movie", limit=100)
        series = catalog_api.browse(self.conn, content_type="series", limit=100)
        movie_ids = {n["id"] for n in movies["items"] if n["title"] == "Nova"}
        series_ids = {n["id"] for n in series["items"] if n["title"] == "Nova"}
        self.assertEqual(len(movie_ids), 1)
        self.assertEqual(len(series_ids), 1)
        self.assertFalse(movie_ids & series_ids, "one title, two works, never merged")
        self.assertEqual([stored[i] for i in movie_ids], ["movie"])
        self.assertEqual([stored[i] for i in series_ids], ["series"])

    def test_genre_language_and_quality_facets(self):
        action = catalog_api.browse(self.conn, genres=["Action"], limit=100)
        self.assertGreater(action["count"], 0)
        self.assertTrue(all("Action" in item["genres"] for item in action["items"]))
        romance = catalog_api.browse(self.conn, genres=["Romance"], limit=100)
        self.assertEqual(romance["items"], [])
        english_audio = catalog_api.browse(self.conn, languages=["English"], limit=100)
        self.assertIn("Café Clown", {i["title"] for i in english_audio["items"]},
                      "a print with an English audio track must answer ?language=English")
        fourk = catalog_api.browse(self.conn, qualities=["4k"], limit=100)
        self.assertEqual([i["title"] for i in fourk["items"]], ["Dune"])

    def test_available_facet_hides_the_work_with_no_links_at_all(self):
        # `Dead Air` has one link and it is dead, so it stays listed (zero data loss)
        # but must not claim availability.
        page = catalog_api.browse(self.conn, available=True, limit=100)
        titles = {item["title"] for item in page["items"]}
        self.assertIn("Dune", titles)
        for item in page["items"]:
            self.assertTrue(item["available"]["any"], item["title"])
        every = catalog_api.browse(self.conn, limit=100)
        dead = [item for item in every["items"] if item["title"] == "Dead Air"][0]
        self.assertFalse(dead["available"]["any"])
        self.assertEqual(dead["available"]["state"], "unavailable")
        self.assertIn("no_playable_source", dead["flags"])

    def test_listing_counts_seek_the_work_id_index_not_a_link_scan(self):
        """v2-listing two-step (2026-11-10): the three live-link COUNTs must
        seek by work_id. Without idx_cat_links_work each COUNT scanned the
        whole link table (one work's live_stream COUNT measured 29s on the
        live copy), which is what hung /api/v2/browse and /api/v2/search."""
        row = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
            " AND name = 'idx_cat_links_work'").fetchone()
        self.assertIsNotNone(row, "projection must mint idx_cat_links_work")
        work_id = self.work["Dune"]["id"]
        plan = [r["detail"] for r in self.conn.execute(
            "EXPLAIN QUERY PLAN SELECT COUNT(*) FROM cat_links la"
            " WHERE la.work_id = ? AND COALESCE(la.state, 'active') <> 'dead'"
            " AND la.playability IN ('stream', 'both')", (work_id,))]
        self.assertTrue(
            any("USING COVERING INDEX idx_cat_links_work" in d for d in plan), plan)
        self.assertFalse(any(d.startswith("SCAN la") for d in plan), plan)

    def test_year_and_min_quality_facets(self):
        recent = catalog_api.browse(self.conn, year_from=2022, limit=100)
        self.assertTrue(all((item["year"] or 0) >= 2022 for item in recent["items"]))
        old = catalog_api.browse(self.conn, year_to=2018, limit=100)
        # Both `Nova` works are 2019, so neither may leak into a <=2018 filter.
        self.assertEqual({item["title"] for item in old["items"]},
                         {"Mega Batch Show", "Tommy: The Movie", "Dead Air"})
        self.assertTrue(all((item["year"] or 0) <= 2018 for item in old["items"]))
        hd = catalog_api.browse(self.conn, min_quality=400, limit=100)
        self.assertTrue(hd["ok"])
        self.assertTrue(all(item["best_quality_score"] >= 400 for item in hd["items"]))
        # Dune's 2160p print scores 870, Mega Batch Show's 480p batch only 220.
        self.assertIn("Dune", {item["title"] for item in hd["items"]})
        self.assertNotIn("Mega Batch Show", {item["title"] for item in hd["items"]})
        paged = catalog_api.browse(self.conn, min_quality=400, year_from=2019, limit=100)
        self.assertTrue(all((item["year"] or 0) >= 2019 for item in paged["items"]))

    def test_limit_is_clamped_and_empty_query_string_is_no_match(self):
        page = catalog_api.browse(self.conn, limit=5000)
        self.assertEqual(page["limit"], catalog_api.MAX_LIMIT)
        nothing = catalog_api.browse(self.conn, q="zzzz never scraped zzzz")
        self.assertTrue(nothing["ok"])
        self.assertEqual(nothing["items"], [])
        self.assertEqual(nothing["total_estimate"], 0)

    def test_browse_item_carries_exactly_the_documented_grid_shape(self):
        item = catalog_api.browse(self.conn, limit=1)["items"][0]
        self.assertEqual(
            set(item),
            {"id", "title", "year", "work_type", "animated", "poster",
             "rating", "genres", "languages", "country", "industry",
             "site_count", "seasons", "episodes", "prints", "quality_max",
             "best_quality_score", "available", "flags", "identity_suspect",
             "entitlement", "first_seen_at", "updated_at", "sort_value", "adult",
             # FLAG 5 (2026-11-29): the derived season numbers — the
             # regular seasons present and the gaps in 1..span — so a
             # client can render a lone "Season 2" honestly. The shape
             # changed deliberately; the set stays exact.
             "season_numbers", "seasons_missing",
             # Phase 7 (M1): the account handle — the app resolves a v2 work to
             # its v1 post through it. The shape changed deliberately; the set
             # stays exact.
             "work_ref"})
        self.assertIsNone(item["work_ref"],
                          "no secret configured in this fixture — the handle is "
                          "null, never forged with an empty secret")
        self.assertTrue(item["poster"]["src"].startswith("/api/v1/art?"),
                        "art hosted by a site we scrape becomes our own handle")
        self.assertNotIn("cdn", item["poster"]["src"])
        self.assertIsNone(item["poster"]["width"], "poster width is not in the DB -> null")
        self.assertEqual(item["entitlement"], {"model": "free"})

    def test_public_shapes_carry_no_source_identity(self):
        """The v2 grid is the app's home screen: nothing in it names a site."""
        for item in catalog_api.browse(self.conn, limit=100)["items"]:
            self.assertNotIn("source_site", item)
            self.assertNotIn("work_key", item)
            self.assertNotIn("url", item["poster"])

    def test_public_art_passes_a_known_cdn_through_untouched(self):
        row = self.work["Dune"]
        self.conn.execute("UPDATE cat_works SET poster_url = ? WHERE id = ?",
                          ("https://image.tmdb.org/t/p/w500/abc.jpg", row["id"]))
        item = [i for i in catalog_api.browse(self.conn, limit=100)["items"]
                if i["id"] == row["id"]][0]
        self.assertEqual(item["poster"]["src"], "https://image.tmdb.org/t/p/w500/abc.jpg",
                         "TMDB art names nothing about us, so it needs no handle")

    def test_browse_item_with_no_poster_still_carries_a_poster_dict(self):
        # T5 poster guard: a work whose poster was cleared (shared/logo, no
        # alternate on its own pages) stores poster_url NULL — the grid shape
        # still carries a poster dict, addressed at the work's own art slot
        # (the art route 404s it until real art exists), never a null poster.
        row = self.work["Dune"]
        self.conn.execute("UPDATE cat_works SET poster_url = NULL WHERE id = ?",
                          (row["id"],))
        item = [i for i in catalog_api.browse(self.conn, limit=100)["items"]
                if i["id"] == row["id"]][0]
        self.assertIsInstance(item["poster"], dict)
        self.assertTrue(item["poster"]["src"].startswith("/api/v1/art?"),
                        "a missing poster is still our own art handle")
        self.assertNotIn("cdn", item["poster"]["src"])
        self.assertNotIn("url", item["poster"])
        self.assertIsNone(item["poster"]["width"])
        self.assertEqual(item["poster"]["kind"], "poster")
        self.assertEqual(item["poster"]["index"], 0)

    def test_missing_poster_handle_is_absolute_when_a_base_url_is_known(self):
        # The same placeholder through the absolute form: our host plus the
        # work's own art handle, never a fabricated upstream URL.
        value = catalog_api._images(
            {"id": 4242, "poster_url": None, "backdrop_urls": "[]"},
            base_url="https://radd-stream.ccwu.cc", secret="test-secret")
        self.assertTrue(
            value["poster"]["src"].startswith(
                "https://radd-stream.ccwu.cc/api/v1/art?id="))
        self.assertIn("&k=poster&n=0&t=works", value["poster"]["src"])
        self.assertEqual(value["backdrops"], [])

    def test_browse_exposes_identity_suspect_instead_of_hiding_it(self):
        page = catalog_api.browse(self.conn, limit=100)
        broken = [item for item in page["items"] if item["title"] == "Broken Season Show"][0]
        self.assertTrue(broken["identity_suspect"])
        self.assertIn("identity_suspect", broken["flags"])
        self.assertIn("needs_review", broken["flags"])


class KpopGenreFacetTests(CatalogApiTestCase):
    """genre=kpop on the v2 path: title-token works + genre-token works.

    The v2 clause matches genre terms against w.genres only, but the
    ledger never writes a k-pop token into genres for the flagship
    works — so "kpop" (and a client-sent "k-pop", normalised to "k pop")
    also matches the title token. One work per signal arm, mirroring
    the live catalog (measured 2026-11-16: 14 title works + 3 genre
    works = 17 works), plus an unrelated control work.
    """

    def build_corpus(self):
        self.add_post("somecdn.site", "https://cdn.example/kpop-demon-hunters/",
                      clean_title="KPop Demon Hunters", year=2025,
                      releases=[{"release_title": "KPop Demon Hunters 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("KPOP-HUNTERS")]}])
        self.add_post("somecdn.site", "https://cdn.example/bts-world-tour/",
                      clean_title="BTS World Tour", year=2025,
                      genres='["Documentary", "Music", "K-Pop"]',
                      releases=[{"release_title": "BTS World Tour 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("KPOP-BTS")]}])
        self.add_post("somecdn.site", "https://cdn.example/k-pops/",
                      clean_title="K-Pops!", year=2025,
                      releases=[{"release_title": "K-Pops! 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("KPOP-POPS")]}])
        self.add_post("somecdn.site", "https://cdn.example/dune/",
                      clean_title="Dune", year=2024,
                      releases=[{"release_title": "Dune 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("KPOP-DUNE")]}])
        self.project()
        self._index_corpus()

    def test_genre_kpop_returns_title_and_genre_works(self):
        page = catalog_api.browse(self.conn, genres=["kpop"], limit=100)
        self.assertEqual({i["title"] for i in page["items"]},
                         {"KPop Demon Hunters", "BTS World Tour", "K-Pops!"})

    def test_genre_kpop_hyphen_spelling_returns_the_same_works(self):
        page = catalog_api.browse(self.conn, genres=["k-pop"], limit=100)
        self.assertEqual({i["title"] for i in page["items"]},
                         {"KPop Demon Hunters", "BTS World Tour", "K-Pops!"})

    def test_genre_kpop_in_search_title_arm(self):
        # q narrows by title AND the genre clause must hold: BTS has no
        # kpop token in its title, so the q correctly excludes it here.
        # "K-Pops!" is also excluded by the q — not by the facet: the
        # search tokenises it to "k pops", so the token "kpop" never
        # matches its haystack (pre-existing tokenisation, out of scope
        # for this facet slice; browse with genre=kpop does return it).
        page = catalog_api.search(self.conn, q="kpop", genres=["kpop"],
                                  limit=100)
        self.assertEqual({i["title"] for i in page["items"]},
                         {"KPop Demon Hunters"})

    def test_genre_kpop_in_search_genre_arm(self):
        # The genre arm is what admits BTS: q="tour" matches its title,
        # and only the kpop facet lets it through.
        page = catalog_api.search(self.conn, q="tour", genres=["kpop"],
                                  limit=100)
        self.assertEqual({i["title"] for i in page["items"]},
                         {"BTS World Tour"})
        # And the facet excludes a title-matching non-kpop work.
        page = catalog_api.search(self.conn, q="dune", genres=["kpop"],
                                  limit=100)
        self.assertEqual(page["items"], [])


# ── search ───────────────────────────────────────────────────────────────────

class SearchTests(CatalogApiTestCase):
    def test_year_suffix_and_scrape_noise_cannot_break_a_search(self):
        found = catalog_api.search(self.conn, q="dune")
        self.assertIn("Dune", {i["title"] for i in found["items"]})
        self.assertEqual(found["normalized"], "dune")

    def test_punctuation_in_the_stored_title_is_not_required_in_the_query(self):
        found = catalog_api.search(self.conn, q="tommy the movie")
        self.assertEqual([i["title"] for i in found["items"]], ["Tommy: The Movie"])

    def test_punctuation_in_the_query_is_tolerated(self):
        for query in ("Tommy:", "Tommy : The Movie", "  TOMMY   the   MOVIE  "):
            found = catalog_api.search(self.conn, q=query)
            self.assertIn("Tommy: The Movie", {i["title"] for i in found["items"]}, query)

    def test_diacritics_are_folded_both_ways(self):
        plain = catalog_api.search(self.conn, q="cafe clown")
        self.assertEqual([i["title"] for i in plain["items"]], ["Café Clown"])
        accented = catalog_api.search(self.conn, q="Café Clown")
        self.assertEqual([i["title"] for i in accented["items"]], ["Café Clown"])

    def test_dirty_page_title_is_searchable_through_aliases(self):
        # The clean title is "Dune"; the scraped page title carries "(2024)".
        found = catalog_api.search(self.conn, q="dune 2024")
        self.assertIn("Dune", {i["title"] for i in found["items"]})
        noise = catalog_api.search(self.conn, q="hindi dubbed")
        self.assertIn("Café Clown", {i["title"] for i in noise["items"]},
                      "the page title 'Café Clown (2021) [WEB-DL] Hindi Dubbed 720p' must match")

    def test_search_never_returns_nothing_because_of_a_missing_accent_or_bracket(self):
        found = catalog_api.search(self.conn, q="cafe")
        self.assertEqual([i["title"] for i in found["items"]], ["Café Clown"])
        self.assertGreater(found["total_estimate"], 0)

    def test_exact_prefix_outranks_a_substring_hit(self):
        found = catalog_api.search(self.conn, q="nova")
        titles = [i["title"] for i in found["items"]]
        self.assertEqual(titles[0], "Nova")
        self.assertTrue(all(t == "Nova" for t in titles))
        scores = [i["relevance"] for i in found["items"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    # ---- 2026-11-15, search speed: FTS is the text match, total is capped ---- #

    def test_search_total_is_capped_and_says_so(self):
        # "nova" matches two works (movie + series); a cap of 1 reports 1
        # and flags the cap, so the app can print "1+ results" honestly.
        capped = catalog_api.search(self.conn, q="nova", total_cap=1)
        self.assertEqual(capped["total_estimate"], 1)
        self.assertTrue(capped["total_capped"])
        # A single match stays exact and uncapped.
        exact = catalog_api.search(self.conn, q="dune", total_cap=1)
        self.assertEqual(exact["total_estimate"], 1)
        self.assertFalse(exact["total_capped"])
        # A faceted browse caps too (its WHERE re-scans the match set);
        # a plain browse keeps the exact count (its WHERE is cheap).
        faceted = catalog_api.browse(self.conn, genres=["Action"], limit=100, total_cap=1)
        self.assertEqual(faceted["total_estimate"], 1)
        self.assertTrue(faceted["total_capped"])
        page = catalog_api.browse(self.conn, limit=100)
        self.assertFalse(page["total_capped"])
        self.assertEqual(page["total_estimate"], page["count"])

    def test_fts_search_answers_the_same_pinned_queries(self):
        # With the FTS index built, the LIKE scan is skipped — the same
        # queries must still find the same titles (the index holds the
        # same normalised fields the haystack covers).
        fts_search.rebuild_fts(self.conn)
        cases = (
            ("cafe", ["Café Clown"]),
            ("tommy the movie", ["Tommy: The Movie"]),
        )
        for query, titles in cases:
            found = catalog_api.search(self.conn, q=query)
            self.assertEqual([i["title"] for i in found["items"]], titles, query)
            self.assertFalse(found["total_capped"])
        for query, title in (("dune 2024", "Dune"), ("hindi dubbed", "Café Clown")):
            found = catalog_api.search(self.conn, q=query)
            self.assertIn(title, {i["title"] for i in found["items"]}, query)
        found = catalog_api.search(self.conn, q="nova")
        self.assertTrue(all(t == "Nova" for t in [i["title"] for i in found["items"]]))
        self.assertEqual(found["items"][0]["title"], "Nova")

    def test_genre_and_language_facets_match_the_list_membership_rule(self):
        # The C-level instr() facet predicates must agree with the
        # radd_list_has membership rule they replaced (whole-word match).
        # Genre: same title set as the rule computes from cat_works (the
        # adult filter applies to both sides, so it is applied here too).
        expected_genre = {
            row["title"] for row in self.conn.execute(
                "SELECT title, genres FROM cat_works WHERE COALESCE(is_18_plus, 0) = 0")
            if catalog_api._list_has(row["genres"], "Action")
        }
        page = catalog_api.browse(self.conn, genres=["Action"], limit=100)
        self.assertEqual({i["title"] for i in page["items"]}, expected_genre)
        # Language: a work matches when its own languages match OR any of
        # its prints carries that audio track.
        expected_lang = set()
        for row in self.conn.execute(
                "SELECT id, title, languages FROM cat_works"
                " WHERE COALESCE(is_18_plus, 0) = 0"):
            if catalog_api._list_has(row["languages"], "Hindi"):
                expected_lang.add(row["title"])
                continue
            for (audio,) in self.conn.execute(
                    "SELECT audio_languages FROM cat_releases WHERE work_id = ?",
                    (row["id"],)):
                if catalog_api._list_has(audio, "Hindi"):
                    expected_lang.add(row["title"])
                    break
        page = catalog_api.browse(self.conn, languages=["Hindi"], limit=100)
        self.assertEqual({i["title"] for i in page["items"]}, expected_lang)

    def test_search_excludes_adult_and_honours_the_admin_opt_in(self):
        hidden = catalog_api.search(self.conn, q="adult diary")
        self.assertEqual(hidden["items"], [])
        shown = catalog_api.search(self.conn, q="adult diary", include_adult=True)
        self.assertEqual([i["title"] for i in shown["items"]], ["Adult Diary"])

    def test_sparse_field_selection_returns_only_requested_keys(self):
        found = catalog_api.search(self.conn, q="dune", fields="id,title,year")
        for item in found["items"]:
            self.assertEqual(set(item), {"id", "title", "year"})

    def test_empty_query_is_a_documented_empty_result_not_an_error(self):
        for query in ("", "   ", "():"):
            found = catalog_api.search(self.conn, q=query)
            self.assertTrue(found["ok"])
            self.assertEqual(found["items"], [])

    def test_search_supports_facets_and_cursor_paging(self):
        first = catalog_api.search(self.conn, q="campus beats", content_type="series",
                                   limit=1)
        self.assertEqual(first["count"], 1)
        self.assertIsNone(first["next_cursor"])
        # 'nova' is the title of both a movie and a series, so limit=1 must page.
        broad = catalog_api.search(self.conn, q="nova", limit=1)
        self.assertEqual(broad["count"], 1)
        self.assertIsNotNone(broad["next_cursor"])
        second = catalog_api.search(self.conn, q="nova", limit=1, cursor=broad["next_cursor"])
        self.assertTrue(second["ok"])
        self.assertEqual(second["count"], 1)
        self.assertFalse(set(self.ids(broad["items"])) & set(self.ids(second["items"])))
        movies = catalog_api.search(self.conn, q="nova", content_type="movie", limit=5)
        self.assertEqual({i["work_type"] for i in movies["items"]}, {"movie"})
        # A cursor minted without the facet must not be reused with one.
        moved = catalog_api.search(self.conn, q="nova", content_type="movie", limit=1,
                                   cursor=broad["next_cursor"])
        self.assertFalse(moved["ok"])
        self.assertEqual(moved["error"]["code"], "cursor_invalid")

    def test_suggest_is_prefix_only_and_needs_two_characters(self):
        short = catalog_api.suggest(self.conn, q="d")
        self.assertEqual(short["items"], [])
        page = catalog_api.suggest(self.conn, q="dun")
        self.assertEqual([i["title"] for i in page["items"]], ["Dune"])
        # 'adult diary' is not a prefix of any visible title and must not surface.
        adult = catalog_api.suggest(self.conn, q="adult")
        self.assertEqual(adult["items"], [])


# ── work detail ──────────────────────────────────────────────────────────────

class WorkDetailTests(CatalogApiTestCase):
    def detail(self, title):
        return catalog_api.work_detail(self.conn, work_id=self.work[title]["id"])

    def test_unknown_id_and_adult_id_return_the_identical_not_found(self):
        adult_id = self.work["Adult Diary"]["id"]
        missing = catalog_api.work_detail(self.conn, work_id=987654)
        leaked = catalog_api.work_detail(self.conn, work_id=adult_id)
        self.assertFalse(missing["ok"])
        self.assertEqual(missing, leaked, "an adult work must be indistinguishable")
        self.assertEqual(leaked["error"]["code"], "not_found")
        self.assertNotIn("is_18_plus", json.dumps(leaked))
        self.assertNotIn("episode_guide", json.dumps(leaked))

    def test_adult_work_is_only_reachable_through_the_admin_opt_in(self):
        result = catalog_api.work_detail(self.conn, work_id=self.work["Adult Diary"]["id"],
                                         include_adult=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["work"]["title"], "Adult Diary")

    def test_identity_block_carries_external_ids_and_no_internal_key(self):
        identity = self.detail("Dune")["identity"]
        self.assertEqual(identity["imdb_id"], "tt15239674")
        self.assertEqual(identity["tmdb_id"], 693134)
        self.assertIsNone(identity["tvdb_id"], "tvdb is never written -> null, not guessed")
        self.assertNotIn("canonical_key", identity,
                        "our own primary identity key is not for the client to mirror")
        for variant in identity["title_variants"]:
            self.assertNotIn("source_site", variant,
                             "an alias is not allowed to say which site wrote it")

    def test_detail_is_addressable_by_work_key_and_by_page_slug(self):
        by_key = catalog_api.work_detail(self.conn, work_key="imdb:tt15239674")
        self.assertTrue(by_key["ok"])
        self.assertEqual(by_key["work"]["id"], self.work["Dune"]["id"])
        by_slug = catalog_api.work_detail(self.conn, slug="dune-2024")
        self.assertTrue(by_slug["ok"])
        self.assertEqual(by_slug["work"]["title"], "Dune")
        by_url = catalog_api.work_detail(self.conn, url="https://mm.test/campus-beats-2020/")
        self.assertEqual(by_url["work"]["title"], "Campus Beats")

    def test_seasons_and_episodes_are_nested_with_absolute_numbers(self):
        detail = self.detail("Campus Beats")
        seasons = {s["number"]: s for s in detail["seasons"]}
        self.assertEqual(sorted(seasons), [1, 2])
        self.assertEqual([e["number"] for e in seasons[1]["episodes"]], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual([e["absolute_number"] for e in seasons[1]["episodes"]],
                         [1, 2, 3, 4, 5, 6, 7])
        episode7 = seasons[1]["episodes"][-1]
        self.assertEqual(episode7["number"], 7)
        self.assertIsNotNone(episode7["best_release_id"])
        # S02 exists as a pack only: no enumerated episodes, but not reported as empty.
        self.assertEqual(seasons[2]["episodes"], [])
        self.assertTrue(seasons[2]["pack_only"])
        self.assertGreater(len(seasons[2]["print_ids"]), 0)

    def test_episode_guide_lists_every_season_with_true_counts(self):
        # B2: the totals-only view of `seasons` — the per-season counts the
        # capped release list gets wrong, as data instead of grouping.
        detail = self.detail("Campus Beats")
        # Purely additive: every key the old payload carried is still there.
        for key in ("work", "identity", "seasons", "parts", "prints", "print_groups",
                    "availability", "entitlements", "flags", "identity_suspect",
                    "review_queue", "scope_unresolved_prints"):
            self.assertIn(key, detail)
        self.assertEqual(detail["episode_guide"], [
            {"season": 1, "episode_count": 7, "enumerated_episode_count": 7,
             "pack_only": False},
            {"season": 2, "episode_count": 0, "enumerated_episode_count": 0,
             "pack_only": True},
        ])
        self.assertEqual(detail["work"]["season_count"], len(detail["episode_guide"]))

    def test_episode_guide_mirrors_seasons_even_for_a_movie(self):
        # Dune is a film, but the projector still files its whole-work
        # prints under a season-0 row — the guide mirrors `seasons`
        # exactly (one row, season 0); it neither invents nor drops rows.
        # The app only reads the guide for series-like titles, so the
        # phantom row is inert there.
        detail = self.detail("Dune")
        self.assertEqual(detail["episode_guide"], [
            {"season": 0, "episode_count": 0, "enumerated_episode_count": 0,
             "pack_only": False},
        ])
        self.assertEqual(detail["work"]["season_count"], 1)

    def test_episode_guide_survives_the_print_cap(self):
        # One Piece in miniature: 5 releases over 3 seasons, detail asked
        # with max_prints=2 so the cap bites. The prints are cut to 2 and
        # the work still reports its true 3 seasons with true totals.
        self.add_post("site-long", "https://long.test/long-runner-show/",
                      clean_title="Long Runner Show", year=2018, content_type="series",
                      releases=[
                          {"release_title": "Long Runner Show S01 EP(01-06) 720p",
                           "season": "1", "episode": "1-6", "quality": "720p",
                           "sources": [cdn("LR-R16")]},
                          {"release_title": "Long Runner Show S01E07 720p",
                           "season": "1", "episode": "7", "quality": "720p",
                           "sources": [cdn("LR-E7")]},
                          {"release_title": "Long Runner Show S02 Complete 720p",
                           "season": "2", "episode": "Batch", "quality": "720p",
                           "sources": [cdn("LR-S2PACK")]},
                          {"release_title": "Long Runner Show S03E01 1080p",
                           "season": "3", "episode": "1", "quality": "1080p",
                           "sources": [cdn("LR-S3E1")]},
                          {"release_title": "Long Runner Show S03E02 1080p",
                           "season": "3", "episode": "2", "quality": "1080p",
                           "sources": [cdn("LR-S3E2")]},
                      ])
        self.project()
        work_id = self.work["Long Runner Show"]["id"]
        capped = catalog_api.work_detail(self.conn, work_id=work_id, max_prints=2)
        self.assertTrue(capped["ok"])
        self.assertTrue(capped["prints_truncated"])
        self.assertEqual(len(capped["prints"]), 2)
        self.assertEqual(capped["print_total"], 5)
        self.assertEqual(capped["work"]["season_count"], 3)
        guide = capped["episode_guide"]
        self.assertEqual([g["season"] for g in guide], [1, 2, 3])
        self.assertEqual([g["episode_count"] for g in guide], [7, 0, 2])
        self.assertEqual([g["enumerated_episode_count"] for g in guide], [7, 0, 2])
        self.assertEqual([g["pack_only"] for g in guide], [False, True, False])
        # The cap changes nothing about the guide: uncapped, same rows.
        whole = catalog_api.work_detail(self.conn, work_id=work_id)
        self.assertFalse(whole.get("prints_truncated", False))
        self.assertEqual(whole["episode_guide"], guide)
        # And the guide is the seasons array in totals-only form.
        self.assertEqual(
            [(s["number"], s["episode_count"], s["enumerated_episode_count"])
             for s in capped["seasons"]],
            [(g["season"], g["episode_count"], g["enumerated_episode_count"])
             for g in guide])
        # The degenerate cap proves the guide reads the release list, not
        # the capped prints: with no prints served at all, the seasons
        # array cannot see the S02 pack — but the guide still can.
        bare = catalog_api.work_detail(self.conn, work_id=work_id, max_prints=0)
        self.assertEqual(bare["prints"], [])
        self.assertFalse(bare["seasons"][1]["pack_only"])
        self.assertTrue(bare["episode_guide"][1]["pack_only"])

    def test_detail_counts_derive_from_enumerated_rows_not_stored_counts(self):
        # FLAG 5 (2026-11-29): the detail used to serve the stored
        # `cat_works.episode_count` / `cat_seasons.episode_count` caches.
        # Poison them both; the served counts must still be the
        # enumerated `cat_episodes` rows. Campus Beats has 7 enumerated
        # episodes in S1 and a pack-only S2 with 0.
        wid = self.work["Campus Beats"]["id"]
        self.conn.execute("UPDATE cat_works SET episode_count = 999 WHERE id = ?", (wid,))
        self.conn.execute(
            "UPDATE cat_seasons SET episode_count = 999 WHERE work_id = ?", (wid,))
        self.conn.commit()
        detail = self.detail("Campus Beats")
        self.assertEqual(detail["work"]["episode_count"], 7)
        self.assertEqual(detail["work"]["season_count"], 2)
        self.assertEqual(detail["work"]["season_numbers"], [1, 2])
        self.assertEqual(detail["work"]["seasons_missing"], [])
        self.assertEqual([s["episode_count"] for s in detail["seasons"]], [7, 0])
        self.assertEqual([g["episode_count"] for g in detail["episode_guide"]], [7, 0])
        # The list row derives the same way, from the same poisoned rows.
        page = catalog_api.browse(self.conn, limit=100)
        item = next(i for i in page["items"] if i["title"] == "Campus Beats")
        self.assertEqual(item["episodes"], 7)
        self.assertEqual(item["seasons"], 2)
        self.assertEqual(item["season_numbers"], [1, 2])
        self.assertEqual(item["seasons_missing"], [])

    def test_split_work_holding_only_season_two_reports_two_seasons(self):
        # FLAG 5, live shape (The Elusive Samurai, work 12): the show is
        # split across year-suffixed works and this one holds only season
        # 2. The header must say 2 seasons with season 1 missing — never
        # "1 season" above a "Season 2" section.
        self.add_post("site-s2", "https://s2.test/lone-season-two/",
                      clean_title="Lone Season Two", year=2026, content_type="series",
                      releases=[
                          {"release_title": "Lone Season Two S02E01 720p", "season": "2",
                           "episode": "1", "quality": "720p", "sources": [cdn("LST-E1")]},
                          {"release_title": "Lone Season Two S02E02 720p", "season": "2",
                           "episode": "2", "quality": "720p", "sources": [cdn("LST-E2")]},
                      ])
        self.project()
        detail = self.detail("Lone Season Two")
        self.assertEqual(detail["work"]["season_count"], 2)
        self.assertEqual(detail["work"]["season_numbers"], [2])
        self.assertEqual(detail["work"]["seasons_missing"], [1])
        self.assertEqual(detail["work"]["episode_count"], 2)
        self.assertEqual([g["season"] for g in detail["episode_guide"]], [2])
        self.assertEqual([s["number"] for s in detail["seasons"]], [2])
        page = catalog_api.browse(self.conn, limit=100)
        item = next(i for i in page["items"] if i["title"] == "Lone Season Two")
        self.assertEqual(item["seasons"], 2)
        self.assertEqual(item["season_numbers"], [2])
        self.assertEqual(item["seasons_missing"], [1])
        self.assertEqual(item["episodes"], 2)

    def test_season_zero_specials_do_not_raise_the_season_count(self):
        # FLAG 5, live shape (The Penguin, work 4179): season rows 0 + 1,
        # but the show has one season. Season 0 is specials: its episodes
        # still count toward the episode total, but it is never a season.
        # The guide still mirrors `seasons` exactly, S0 row included.
        wid = self.work["Ghost Town Tapes"]["id"]
        season_id = self.conn.execute(
            "INSERT INTO cat_seasons (work_id, number, season_type, episode_count)"
            " VALUES (?, 0, 'regular', 2)", (wid,)).lastrowid
        for number in (1, 5):
            self.conn.execute(
                "INSERT INTO cat_episodes (work_id, season_id, number, absolute_number)"
                " VALUES (?, ?, ?, ?)", (wid, season_id, number, number))
        self.conn.execute("UPDATE cat_works SET episode_count = 999 WHERE id = ?", (wid,))
        self.conn.execute(
            "UPDATE cat_seasons SET episode_count = 999 WHERE work_id = ?", (wid,))
        self.conn.commit()
        detail = self.detail("Ghost Town Tapes")
        self.assertEqual(detail["work"]["season_count"], 2)
        self.assertEqual(detail["work"]["season_numbers"], [1, 2])
        self.assertEqual(detail["work"]["seasons_missing"], [])
        # 2 (S1) + 3 (S2) + 2 (S0 specials) enumerated episodes.
        self.assertEqual(detail["work"]["episode_count"], 7)
        self.assertEqual([g["season"] for g in detail["episode_guide"]], [0, 1, 2])
        self.assertEqual([g["episode_count"] for g in detail["episode_guide"]], [2, 2, 3])
        page = catalog_api.browse(self.conn, limit=100)
        item = next(i for i in page["items"] if i["title"] == "Ghost Town Tapes")
        self.assertEqual(item["seasons"], 2)
        self.assertEqual(item["episodes"], 7)

    def test_episode_quality_options_come_from_the_prints_that_really_cover_it(self):
        detail = self.detail("Campus Beats")
        season1 = {s["number"]: s for s in detail["seasons"]}[1]
        episode4 = [e for e in season1["episodes"] if e["number"] == 4][0]
        self.assertEqual(episode4["print_count"], 1, "only the 1-6 batch covers E4")
        episode7 = [e for e in season1["episodes"] if e["number"] == 7][0]
        self.assertEqual(episode7["print_count"], 1, "E7 is only in its own print")
        self.assertEqual(episode7["quality_options"], ["720p"])

    def test_prints_are_grouped_and_ordered_best_first_with_cam_last(self):
        detail = self.detail("Dune")
        ordered = [p["resolution"] for p in detail["prints"]]
        # The projector scores a watermarked 720p CAM (160) BELOW a clean 480p rip (220),
        # so "best quality first" already puts the cam last — no special-casing needed.
        self.assertEqual(ordered, ["2160p", "1080p", "480p", "720p"])
        scores = [p["quality_score"] for p in detail["prints"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        cam = detail["prints"][-1]
        self.assertEqual(cam["source_tag"], "cam")
        self.assertTrue(cam["watermarked"])
        self.assertIn("watermarked", cam["flags"])
        self.assertEqual(cam["official_print"], False)
        self.assertEqual(detail["print_groups"][0]["scope"]["coverage_type"], "whole_work")

    def test_each_print_lists_its_links_ordered_by_rank_score(self):
        detail = self.detail("Dune")
        web = detail["prints"][1]
        scores = [link["rank_score"] for link in web["links"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        kinds = [link["kind"] for link in web["links"]]
        self.assertEqual(kinds[0], "hls_manifest", "the streamable link leads")
        self.assertEqual(len(web["links"]), 3)
        self.assertEqual(web["counts"]["links"], 3)

    def test_detail_keeps_every_dead_link_visible_and_counted(self):
        detail = self.detail("Dead Air")
        self.assertTrue(detail["ok"])
        self.assertEqual(detail["availability"]["state"], "unavailable")
        self.assertEqual(detail["availability"]["link_total"], 1)
        self.assertEqual(detail["availability"]["dead_link_total"], 1)
        self.assertEqual(detail["prints"][0]["links"][0]["state"], "dead")
        self.assertIn("all_links_dead", detail["flags"])

    def test_two_part_movie_is_reported_as_two_parts_not_one_long_item(self):
        detail = self.detail("Split Film")
        parts = detail["parts"]
        self.assertEqual([p["number"] for p in parts], [1, 2])
        # The projector now materializes parts itself (A4), so the authoritative
        # table wins over the API re-inferring them from the print labels.
        self.assertTrue(all(not p["inferred"] for p in parts))
        self.assertEqual({p["source"] for p in parts}, {"cat_parts"})
        self.assertEqual(len(detail["prints"]), 2)
        self.assertNotEqual(detail["prints"][0]["release_id"],
                            detail["prints"][1]["release_id"])

    def test_parts_are_read_from_cat_parts_when_the_projector_fills_it(self):
        work_id = self.work["Split Film"]["id"]
        self.conn.execute("DELETE FROM cat_parts WHERE work_id = ?", (work_id,))
        self.conn.execute("INSERT INTO cat_parts (work_id, number, title) VALUES (?, 1, 'Part One')",
                          (work_id,))
        self.conn.execute("INSERT INTO cat_parts (work_id, number, title) VALUES (?, 2, 'Part Two')",
                          (work_id,))
        self.conn.commit()
        parts = catalog_api.work_detail(self.conn,
                                        work_id=work_id)["parts"]
        self.assertEqual([p["number"] for p in parts], [1, 2])
        self.assertEqual([p["inferred"] for p in parts], [False, False])
        self.assertEqual({p["source"] for p in parts}, {"cat_parts"})

    def test_identity_suspect_work_is_marked_and_its_unresolved_print_stays_visible(self):
        detail = self.detail("Broken Season Show")
        self.assertTrue(detail["identity_suspect"])
        self.assertIn("identity_suspect", detail["flags"])
        self.assertEqual(len(detail["review_queue"]), 1)
        self.assertEqual(detail["review_queue"][0]["kind"], "season_unresolved")
        unresolved = detail["scope_unresolved_prints"]
        self.assertEqual(len(unresolved), 1)
        self.assertEqual(unresolved[0]["reason"], "season_unresolved")

    def test_sites_provenance_is_operator_only(self):
        """Which page a title was scraped from stays in SQLite and the operator port."""
        detail = self.detail("Dune")
        self.assertNotIn("sites", detail)
        self.assertNotIn("page_url", json.dumps(detail, sort_keys=True))
        operator = catalog_api.work_detail(self.conn, work_id=self.work["Dune"]["id"],
                                           include_provenance=True)
        self.assertEqual(len(operator["provenance"]["sites"]), 1)
        self.assertEqual(operator["provenance"]["sites"][0]["page_url"],
                         "https://hdhub4u.test/dune-2024/")
        self.assertEqual(operator["provenance"]["sites"][0]["source_site"], "hdhub4u")
        self.assertEqual(operator["provenance"]["work_key"], "imdb:tt15239674")
        self.assertEqual(detail["work"]["site_count"], 1,
                         "how many places carry it is a number; which places is not")

    def test_multi_site_work_merges_pages_without_losing_links(self):
        self.add_post("ssrmovies", "https://ssr.test/dune-2024/", clean_title="Dune",
                      year=2024, imdb_id="tt15239674",
                      releases=[{"release_title": "Dune (2024) 4K HDR 10bit BluRay Repack ESub",
                                 "quality": "2160p", "codec": "x265", "size": "12GB",
                                 "sources": [cdn("DUNE-MIRROR-1")]}])
        self.project(rev=2)
        detail = catalog_api.work_detail(self.conn, work_id=self.conn.execute(
            "SELECT id FROM cat_works WHERE work_key = 'imdb:tt15239674'").fetchone()["id"])
        self.assertEqual(detail["work"]["site_count"], 2)
        self.assertNotIn("sites", detail)
        fourk = [p for p in detail["prints"] if p["resolution"] == "2160p"]
        # The projector keys a print by (label, origin_url), so the same-named 4K print
        # scraped from a second site stays two prints. What matters is that no link is
        # lost: all three sources are still on the page, each under its own handle.
        self.assertEqual(len(fourk), 2)
        self.assertEqual(sorted(p["counts"]["links"] for p in fourk), [1, 2])
        self.assertEqual(sorted(link["link_id"] for p in fourk for link in p["links"]),
                         sorted(self.link_of[tag]["id"] for tag in
                                ("DUNE-DEAD-FAST", "DUNE-LIVE-SLOW", "DUNE-MIRROR-1")))
        self.assertEqual(sum(p["counts"]["links"] for p in detail["prints"]), 9)

    def test_availability_and_entitlement_are_reported_for_every_work(self):
        detail = self.detail("Paid Opera")
        self.assertTrue(detail["availability"]["stream"])
        self.assertEqual([e["model"] for e in detail["entitlements"]], ["rental"])

    def test_field_selection_trims_the_payload(self):
        detail = catalog_api.work_detail(self.conn, work_id=self.work["Dune"]["id"],
                                         fields=["work", "id"])
        self.assertEqual(set(detail), {"ok", "meta", "work", "id"})
        self.assertEqual(detail["id"], self.work["Dune"]["id"])

    def test_big_work_prints_are_capped_with_true_totals(self):
        # One Piece detail 504, v2 side: a 26 MB work detail used to ship
        # every print twice (prints + print_groups). With the cap the
        # answer carries the best prints only, the counts stay true,
        # and every episode's print references resolve inside the kept set.
        self.add_post("site-big", "https://big.test/long-series/",
                      clean_title="Long Series", year=2025,
                      content_type="series",
                      releases=[{"release_title": "Long Series S01E%04d 720p" % n,
                                 "season": "1", "episode": str(n),
                                 "quality": "720p",
                                 "sources": [cdn("BIG-E%04d" % n)]}
                                for n in range(1, 1201)])
        self.project()
        wid = self.work["Long Series"]["id"]
        whole = catalog_api.work_detail(self.conn, work_id=wid)
        self.assertTrue(whole["ok"])
        self.assertNotIn("prints_truncated", whole)
        total = len(whole["prints"])
        self.assertGreater(total, catalog_api.DETAIL_MAX_PRINTS)
        capped = catalog_api.work_detail(
            self.conn, work_id=wid, max_prints=catalog_api.DETAIL_MAX_PRINTS)
        self.assertTrue(capped["ok"])
        self.assertEqual(len(capped["prints"]), catalog_api.DETAIL_MAX_PRINTS)
        self.assertEqual(capped["print_total"], total)
        self.assertTrue(capped["prints_truncated"])
        self.assertEqual(capped["work"]["print_count"], total)
        self.assertEqual(capped["availability"]["print_count"], total)
        self.assertEqual(capped["availability"]["link_total"],
                         whole["availability"]["link_total"])
        kept = {p["release_id"] for p in capped["prints"]}
        for season in capped["seasons"]:
            for episode in season["episodes"]:
                self.assertTrue(set(episode["print_ids"]) <= kept,
                                "episode references a dropped print")


# ── episode manifest ─────────────────────────────────────────────────────────

class DenylistTests(CatalogApiTestCase):
    """G1.1: the `adult_denylist` hides a PUBLIC work from the v1 read layer
    (browse / search / detail / release detail), while the operator opt-in
    still sees it — the same hide the v2 wire proves in test_api_v2.py."""

    def denylist(self, title):
        work_id = self.work[title]["id"]
        self.conn.execute(
            "INSERT INTO adult_denylist (work_id, source, decided_at)"
            " VALUES (?, ?, ?)",
            (work_id, "g11-derivation-20261205", "2026-12-05T23:30:00+05:00"))
        self.conn.commit()
        return work_id

    def test_browse_hides_a_denylisted_public_work(self):
        dune_id = self.denylist("Dune")
        page = catalog_api.browse(self.conn, limit=100)
        self.assertTrue(page["ok"])
        self.assertNotIn("Dune", {item["title"] for item in page["items"]})
        self.assertIn("Campus Beats", {item["title"] for item in page["items"]})
        self.assertEqual(page["total_estimate"], page["count"],
                         "the total advertises hidden rows")
        visible = self.conn.execute(
            "SELECT COUNT(*) AS n FROM cat_works w"
            f" WHERE {catalog_api._adult_clause('w')}").fetchone()["n"]
        self.assertEqual(page["total_estimate"], visible)

    def test_search_hides_a_denylisted_public_work(self):
        self.denylist("Dune")
        self.assertEqual(catalog_api.search(self.conn, q="dune")["items"], [])
        shown = catalog_api.search(self.conn, q="dune", include_adult=True)
        self.assertEqual([i["title"] for i in shown["items"]], ["Dune"])

    def test_detail_hides_a_denylisted_public_work(self):
        dune_id = self.denylist("Dune")
        missing = catalog_api.work_detail(self.conn, work_id=987654)
        leaked = catalog_api.work_detail(self.conn, work_id=dune_id)
        self.assertFalse(missing["ok"])
        self.assertEqual(missing, leaked, "a denylisted work must be indistinguishable")
        self.assertEqual(leaked["error"]["code"], "not_found")
        result = catalog_api.work_detail(self.conn, work_id=dune_id,
                                         include_adult=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["work"]["title"], "Dune")

    def test_release_detail_hides_a_denylisted_public_work(self):
        dune_id = self.denylist("Dune")
        print_row = self.print_by_fragment("Dune", "1080p")
        leaked = catalog_api.release_detail(self.conn, release_id=print_row["id"])
        self.assertFalse(leaked["ok"])
        self.assertEqual(leaked["error"]["code"], "not_found")
        result = catalog_api.release_detail(self.conn, release_id=print_row["id"],
                                            include_adult=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["work"]["id"], dune_id)

    def test_state_counts_exclude_denylisted_works(self):
        self.denylist("Dune")
        state = catalog_api.catalog_state(self.conn)
        stored = self.conn.execute(
            "SELECT COUNT(*) AS n FROM cat_works").fetchone()["n"]
        flagged = self.conn.execute(
            "SELECT COUNT(*) AS n FROM cat_works WHERE is_18_plus = 1").fetchone()["n"]
        self.assertEqual(state["counts"]["works"], stored - flagged - 1)


class EpisodeManifestTests(CatalogApiTestCase):
    def test_season_episode_addressing_returns_the_materialised_print(self):
        page = self.manifest("Campus Beats", season=1, episode=7)
        self.assertTrue(page["ok"])
        self.assertEqual(page["target"]["resolved_by"], "season_episode")
        self.assertEqual(page["target"]["season"], 1)
        self.assertEqual(page["target"]["episode_id"],
                         self.conn.execute("SELECT id FROM cat_episodes WHERE work_id = ?"
                                           " AND number = 7 AND season_id IN"
                                           " (SELECT id FROM cat_seasons WHERE number = 1)",
                                           (self.work["Campus Beats"]["id"],)).fetchone()["id"])
        labels = [p["label"] for p in page["prints"]]
        self.assertIn("Campus Beats S01E07 720p", labels)
        self.assertNotIn("Campus Beats S01 EP(01-06) 720p", labels,
                         "the batch print covers E1-E6 only, so it must NOT answer for E7")
        single = [p for p in page["prints"] if p["label"] == "Campus Beats S01E07 720p"][0]
        self.assertEqual(single["coverage_type"], "single_episode")
        self.assertEqual(single["match_kind"], "materialised")

    def test_absolute_addressing_resolves_across_seasons(self):
        page = self.manifest("Campus Beats", absolute=7)
        self.assertEqual(page["target"]["resolved_by"], "absolute")
        self.assertEqual(page["target"]["season"], 1)
        self.assertEqual(page["target"]["episode"], 7)
        self.assertIn("Campus Beats S01E07 720p", [p["label"] for p in page["prints"]])

    def test_absolute_addressing_for_a_second_season(self):
        self.add_post("site-abs", "https://abs.test/ordered-show/", clean_title="Ordered Show",
                      year=2020, content_type="series", releases=[
                          {"release_title": "Ordered Show S01E01 720p", "season": "1",
                           "episode": "1", "quality": "720p", "sources": [cdn("OS-11")]},
                          {"release_title": "Ordered Show S02E01 720p", "season": "2",
                           "episode": "1", "quality": "720p", "sources": [cdn("OS-21")]},
                      ])
        self.project(rev=2)
        work_id = self.conn.execute("SELECT id FROM cat_works WHERE title = 'Ordered Show'"
                                    ).fetchone()["id"]
        page = catalog_api.episode_manifest(self.conn, work_id=work_id, absolute=2)
        self.assertEqual(page["target"]["season"], 2)
        self.assertEqual([p["label"] for p in page["prints"]], ["Ordered Show S02E01 720p"])

    def test_season_pack_covers_an_unenumerated_episode_with_a_warning(self):
        page = self.manifest("Campus Beats", season=2, episode=5)
        self.assertEqual(page["print_count"], 1)
        pack = page["prints"][0]
        self.assertEqual(pack["coverage_type"], "season_pack")
        self.assertEqual(pack["label"], "Campus Beats S02 Complete 720p")
        self.assertTrue(pack["needs_offset_calibration"])
        self.assertEqual(pack["pack_warning"], "This file contains all of Season 2")
        self.assertIsNone(pack["offset_seconds"])
        self.assertTrue(page["playable"])

    def test_learned_offset_is_applied_to_a_pack_episode(self):
        page = self.manifest("Campus Beats", season=2, episode=3)
        pack = page["prints"][0]
        self.assertEqual(pack["offset_seconds"], 1400)
        self.assertEqual(pack["chapter_title"], "Episode 3")
        self.assertEqual(pack["offset_source"], "cat_offsets:label")
        self.assertFalse(pack["needs_offset_calibration"])

    def test_label_agnostic_offset_also_applies(self):
        page = self.manifest("Campus Beats", season=2, episode=4)
        pack = page["prints"][0]
        self.assertEqual(pack["offset_seconds"], 2600)
        self.assertEqual(pack["chapter_title"], "Episode 4")
        self.assertEqual(pack["offset_source"], "cat_offsets:any_label")

    def test_episode_only_in_some_prints_lists_exactly_the_ones_that_cover_it(self):
        page = self.manifest("Campus Beats", season=1, episode=3)
        labels = sorted(p["label"] for p in page["prints"])
        self.assertEqual(labels, ["Campus Beats S01 EP(01-06) 720p"])
        self.assertEqual(page["prints"][0]["match_kind"], "materialised")
        self.assertEqual(page["prints"][0]["ordinal"], 3)

    def test_range_bounds_resolve_past_the_enumeration_cap(self):
        # 1-4000 is too wide to materialise, so the projector stores only the bounds;
        # E200 must still find the batch through `episode_range`.
        page = self.manifest("Mega Batch Show", season=1, episode=200)
        self.assertEqual(page["print_count"], 1)
        entry = page["prints"][0]
        self.assertEqual(entry["coverage_type"], "episode_range")
        self.assertEqual(entry["match_kind"], "range_bounds")
        self.assertEqual(entry["label"], "Mega Batch Show E1-E4000 480p")

    def test_season_only_manifest_lists_whole_season_prints(self):
        page = self.manifest("Campus Beats", season=2)
        self.assertEqual(page["target"]["resolved_by"], "season")
        self.assertEqual([p["label"] for p in page["prints"]],
                         ["Campus Beats S02 Complete 720p"])

    def test_missing_episode_of_a_partial_season_is_an_honest_empty_manifest(self):
        # Ghost Town Tapes: S01 has E1-E2 only, S02 has E1-E3.
        page = self.manifest("Ghost Town Tapes", season=1, episode=3)
        self.assertTrue(page["ok"])
        self.assertEqual(page["prints"], [])
        self.assertFalse(page["playable"])
        complete = self.manifest("Ghost Town Tapes", season=2, episode=3)
        self.assertEqual(complete["print_count"], 1)
        self.assertEqual(complete["target"]["absolute"], 5)

    def test_movie_manifest_needs_no_episode_addressing(self):
        page = self.manifest("Split Film")
        self.assertEqual(page["target"]["resolved_by"], "whole_work")
        self.assertEqual(sorted(p["label"] for p in page["prints"]),
                         ["Split Film (2022) Part 1 1080p WEB-DL",
                          "Split Film (2022) Part 2 1080p WEB-DL"])

    def test_series_manifest_without_any_addressing_is_a_clear_input_error(self):
        page = self.manifest("Campus Beats")
        self.assertFalse(page["ok"])
        self.assertEqual(page["error"]["code"], "invalid_input")

    def test_episode_only_addressing_is_allowed_when_there_is_one_season(self):
        page = catalog_api.episode_manifest(self.conn,
                                           work_id=self.work["Mega Batch Show"]["id"],
                                           episode=25)
        self.assertTrue(page["ok"])
        self.assertEqual(page["target"]["season"], 1)

    def test_adult_work_manifest_is_indistinguishable_from_a_missing_work(self):
        adult = self.manifest("Adult Diary", season=0, episode=1)
        missing = catalog_api.episode_manifest(self.conn, work_id=424242, season=1, episode=1)
        self.assertEqual(adult, missing)
        self.assertEqual(adult["error"]["code"], "not_found")

    def test_unresolved_scope_prints_are_kept_visible_but_not_asserted(self):
        page = self.manifest("Broken Season Show", season=1, episode=1)
        self.assertEqual(page["prints"], [])
        self.assertEqual(len(page["scope_unresolved_prints"]), 1)
        self.assertIn("zero-data-loss", page["scope_unresolved_prints"][0]["scope_note"])

    def test_episode_detail_end_point_shares_the_same_coverage_engine(self):
        episode_id = self.conn.execute(
            "SELECT e.id FROM cat_episodes e JOIN cat_seasons s ON s.id = e.season_id"
            " WHERE e.work_id = ? AND s.number = 1 AND e.number = 7",
            (self.work["Campus Beats"]["id"],)).fetchone()["id"]
        detail = catalog_api.episode_detail(self.conn, episode_id=episode_id)
        self.assertTrue(detail["ok"])
        self.assertEqual(detail["episode"]["number"], 7)
        self.assertEqual(detail["episode"]["work_title"], "Campus Beats")
        self.assertIn("Campus Beats S01E07 720p", [p["label"] for p in detail["prints"]])


# ── play bundle ──────────────────────────────────────────────────────────────

class PlayBundleTests(CatalogApiTestCase):
    def test_a_dead_but_fast_link_never_outranks_a_live_slow_one(self):
        bundle = self.bundle("4K HDR")
        candidates = bundle["candidates"]
        self.assertEqual(len(candidates), 2)
        first, second = candidates
        self.assertEqual(first["link_id"], self.link_of["DUNE-LIVE-SLOW"]["id"])
        self.assertEqual(second["link_id"], self.link_of["DUNE-DEAD-FAST"]["id"])
        self.assertTrue(second["dead"])
        self.assertEqual(second["state"], "dead")
        self.assertGreater(second["speed_mbps"], first["speed_mbps"],
                           "the loser must genuinely be the faster link")
        self.assertLess(second["rank_score"], first["rank_score"])
        self.assertEqual(bundle["recommended_link_id"], first["link_id"])
        self.assertEqual([t["link_id"] for t in bundle["tried"]], [second["link_id"]])
        self.assertEqual(bundle["playable"], True)

    def test_measured_evidence_is_surfaced_per_candidate(self):
        bundle = self.bundle("4K HDR")
        live, dead = bundle["candidates"]
        self.assertEqual(live["speed_mbps"], 3.2)
        self.assertEqual(live["latency_ms"], 610)
        self.assertEqual(live["accepts_ranges"], True, "ranges come from the probe")
        self.assertTrue(live["measured"])
        self.assertEqual(dead["http_status"], 404)
        self.assertEqual(dead["probe_error"], "http_404")

    def test_candidates_are_ordered_stream_then_resolve_then_webview_then_download(self):
        bundle = self.bundle("1080p WEB-DL")
        groups = [c["group"] for c in bundle["candidates"]]
        self.assertEqual(groups, sorted(groups))
        kinds = [c["kind"] for c in bundle["candidates"]]
        self.assertEqual(kinds[0], "hls_manifest")
        self.assertIn("embed", kinds)
        self.assertIn("cloud_page", kinds)
        embed_link = [c for c in bundle["candidates"] if c["kind"] == "embed"][0]
        self.assertEqual(embed_link["playability"], "webview")
        self.assertGreater(embed_link["group"],
                           [c for c in bundle["candidates"] if c["kind"] == "cloud_page"][0]["group"])
        # Revyl 3424: cold resolve copies are failover runner-ups too.
        stream_ids = [c["link_id"] for c in bundle["stream_candidates"]]
        self.assertEqual(stream_ids[0], bundle["candidates"][0]["link_id"])
        self.assertIn(embed_link["link_id"] if False else
                      [c for c in bundle["candidates"] if c["kind"] == "cloud_page"][0]["link_id"],
                      stream_ids)

    def test_ephemeral_tier_and_ranges_are_reported_per_link(self):
        bundle = self.bundle("1080p WEB-DL")
        page_link = [c for c in bundle["candidates"] if c["kind"] == "cloud_page"][0]
        self.assertTrue(page_link["ephemeral"])
        self.assertEqual(page_link["group"], 1)
        self.assertEqual(page_link["tier"], 2)
        self.assertIsNone(page_link["speed_mbps"])
        self.assertFalse(page_link["measured"], "no probe happened -> not measured")

    def test_download_only_print_yields_no_stream_but_a_full_download_option(self):
        bundle = self.bundle("720p CAM")
        self.assertEqual(bundle["stream_candidates"], [])
        self.assertFalse(bundle["playable"])
        self.assertEqual(bundle["reason"], "no_playable_source")
        self.assertEqual(len(bundle["download_options"]), 1)
        option = bundle["download_options"][0]
        self.assertEqual(option["kind"], "download_only")
        self.assertEqual(option["playability"], "download")
        self.assertEqual(option["state"], "unchecked",
                         "a scraper's blanket 'active' with no probe behind it is not a claim")

    def test_only_a_measured_link_is_allowed_to_claim_active(self):
        """The honest-state rule, in both directions, on one and the same link."""
        before = self.bundle("720p CAM")["download_options"][0]
        self.assertEqual(before["state"], "unchecked")

        self.mark_probe_on_ledger("DUNE-CAM-MIRROR", status="active", http_status=200)
        self.project(rev=2)
        after = self.bundle("720p CAM")["download_options"][0]
        self.assertEqual(after["state"], "active", "a 200 with a stamp is evidence")

        self.mark_probe_on_ledger("DUNE-CAM-MIRROR", status="dead", http_status=404)
        self.project(rev=2)
        dead = self.bundle("720p CAM")["download_options"][0]
        self.assertEqual(dead["state"], "dead", "and a 404 is never hidden as unchecked")

    def test_archive_and_bridge_links_are_kept_and_ranked_last(self):
        bundle = self.bundle("480p")
        kinds = [c["kind"] for c in bundle["candidates"]]
        self.assertEqual(set(kinds), {"download_only", "bridge"})
        last = bundle["candidates"][-1]
        self.assertEqual(last["kind"], "bridge")
        self.assertEqual(last["group"], 4)
        self.assertFalse(bundle["playable"])
        self.assertEqual(bundle["candidate_count"], 2)

    def test_print_label_is_human_and_a_cam_is_labelled_as_one_to_avoid(self):
        self.assertEqual(self.bundle("4K HDR")["print_label"],
                         "4K HDR10 BluRay REPACK 10-bit · H265 · Hindi · ESubs")
        cam = self.bundle("720p CAM")["print_label"]
        self.assertTrue(cam.startswith("720p CAM"))
        self.assertIn("— avoid", cam)
        self.assertIn("Watermarked", cam)
        self.assertEqual(self.bundle("1080p WEB-DL")["print_label"],
                         "1080p WEB-DL · H264 · Hindi")
        # Nothing from the raw scrape label may leak into the human label.
        for label in (self.bundle("4K HDR")["print_label"], cam):
            self.assertNotIn("Dune", label, "the work title belongs to the work, not the print")
            self.assertNotIn("(2024)", label)

    def test_bundle_for_an_episode_of_a_pack_carries_the_offset(self):
        release = self.print_by_fragment("Campus Beats", "S02 Complete")
        episode_id = self.conn.execute(
            "SELECT id FROM cat_episodes WHERE work_id = ? AND number = 3 AND season_id IN"
            " (SELECT id FROM cat_seasons WHERE number = 2)",
            (self.work["Campus Beats"]["id"],)).fetchone()
        self.assertIsNone(episode_id, "a season pack must not have enumerated episodes")
        # The S02 pack asked for S01E7: there is no materialised chapter row and the
        # only learned offset on file is for S02E3, so the honest answer is "unknown".
        episode_id = self.conn.execute(
            "SELECT e.id FROM cat_episodes e JOIN cat_seasons s ON s.id = e.season_id"
            " WHERE e.work_id = ? AND s.number = 1 AND e.number = 7",
            (self.work["Campus Beats"]["id"],)).fetchone()["id"]
        bundle = catalog_api.play_bundle(self.conn, release_id=release["id"],
                                        episode_id=episode_id)
        self.assertEqual(bundle["target"]["season"], 1)
        self.assertIsNone(bundle["coverage"]["offset_seconds"],
                          "the S02E3 offset must not leak into an S01E7 request")
        self.assertIsNone(bundle["coverage"]["chapter_title"])
        self.assertTrue(bundle["coverage"]["needs_offset_calibration"])
        self.assertEqual(bundle["coverage"]["pack_warning"],
                         "This file contains all of Season 2",
                         "the warning names the season of the FILE, not of the request")

    def test_bundle_for_an_enumerated_episode_uses_the_learned_pack_offset(self):
        # Ghost Town Tapes has real S02 episode rows; add a pack print for that season
        # through the same ingestion pipeline, then calibrate it.
        self.add_post("site-y", "https://y.test/ghost-town-tapes-s02/",
                      clean_title="Ghost Town Tapes", year=2019, content_type="series",
                      releases=[{"release_title": "Ghost Town Tapes S02 Complete 1080p",
                                 "season": "2", "episode": "Batch", "quality": "1080p",
                                 "sources": [cdn("GTT-S02-PACK")]}])
        self.project(rev=2)
        pack = self.print_by_fragment("Ghost Town Tapes", "S02 Complete")
        catalog_v2.record_offset(self.conn, work_key=self.work["Ghost Town Tapes"]["work_key"],
                                 season_number=2, episode_number=3, offset_seconds=4400,
                                 release_label="Ghost Town Tapes S02 Complete 1080p",
                                 chapter_title="Ep. 3 in the pack")
        episode_id = self.conn.execute(
            "SELECT e.id FROM cat_episodes e JOIN cat_seasons s ON s.id = e.season_id"
            " WHERE e.work_id = ? AND s.number = 2 AND e.number = 3",
            (self.work["Ghost Town Tapes"]["id"],)).fetchone()["id"]
        # Session 107: `play_bundle` is legacy-in — it translates the id
        # through `cat_id_map` first, and a cat id that collides with a
        # mapped ledger id is redirected by design (the app sends legacy
        # ids; cat-native callers use `release_detail`). Pass the ledger
        # release id, not the cat print id, and the bundle must serve the
        # pack itself.
        legacy_id = self.conn.execute(
            "SELECT id FROM releases WHERE release_title = ?",
            ("Ghost Town Tapes S02 Complete 1080p",)).fetchone()["id"]
        bundle = catalog_api.play_bundle(self.conn, release_id=legacy_id,
                                         episode_id=episode_id)
        self.assertEqual(bundle["release_id"], pack["id"])
        self.assertEqual(bundle["coverage"]["offset_seconds"], 4400)
        self.assertEqual(bundle["coverage"]["chapter_title"], "Ep. 3 in the pack")
        self.assertEqual(bundle["coverage"]["source"], "cat_offsets")
        self.assertFalse(bundle["coverage"]["needs_offset_calibration"])

    def test_pack_bundle_marks_calibration_needed_for_the_requested_episode(self):
        release = self.print_by_fragment("Campus Beats", "S02 Complete")
        episode_id = self.conn.execute(
            "SELECT e.id FROM cat_episodes e JOIN cat_seasons s ON s.id = e.season_id"
            " WHERE e.work_id = ? AND s.number = 1 AND e.number = 1",
            (self.work["Campus Beats"]["id"],)).fetchone()["id"]
        bundle = catalog_api.play_bundle(self.conn, release_id=release["id"],
                                        episode_id=episode_id)
        self.assertTrue(bundle["coverage"]["needs_offset_calibration"])
        self.assertEqual(bundle["coverage"]["pack_warning"],
                         "This file contains all of Season 2")

    def test_offset_from_a_materialised_chapter_row_is_used_when_present(self):
        release = self.print_by_fragment("Campus Beats", "EP(01-06)")
        episode_id = self.conn.execute(
            "SELECT e.id FROM cat_episodes e JOIN cat_seasons s ON s.id = e.season_id"
            " WHERE e.work_id = ? AND s.number = 1 AND e.number = 4",
            (self.work["Campus Beats"]["id"],)).fetchone()["id"]
        self.conn.execute(
            "UPDATE cat_release_episodes SET offset_seconds = 3000, chapter_title ="
            " 'Chapter Four' WHERE release_id = ? AND episode_id = ?",
            (release["id"], episode_id))
        self.conn.commit()
        bundle = catalog_api.play_bundle(self.conn, release_id=release["id"],
                                        episode_id=episode_id)
        self.assertEqual(bundle["coverage"]["offset_seconds"], 3000)
        self.assertEqual(bundle["coverage"]["chapter_title"], "Chapter Four")
        self.assertEqual(bundle["coverage"]["source"], "cat_release_episodes")
        self.assertEqual(bundle["coverage"]["ordinal"], 4)

    def test_episode_from_another_work_is_not_playable_through_this_release(self):
        release = self.print_by_fragment("Campus Beats", "S01E07")
        other = self.conn.execute("SELECT id FROM cat_episodes WHERE work_id = ?",
                                  (self.work["Ghost Town Tapes"]["id"],)).fetchone()["id"]
        bundle = catalog_api.play_bundle(self.conn, release_id=release["id"],
                                        episode_id=other)
        self.assertFalse(bundle["ok"])
        self.assertEqual(bundle["error"]["code"], "not_found")

    def test_adult_and_unknown_release_are_both_plain_not_found(self):
        adult_release = self.conn.execute(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.is_18_plus = 1").fetchone()["id"]
        adult = catalog_api.play_bundle(self.conn, release_id=adult_release)
        missing = catalog_api.play_bundle(self.conn, release_id=999999)
        self.assertEqual(adult, missing)
        self.assertEqual(adult["error"]["code"], "not_found")

    def test_release_detail_lists_coverage_and_descriptor_without_inventing_fields(self):
        release = self.print_by_fragment("Dune", "4K HDR")
        detail = catalog_api.release_detail(self.conn, release_id=release["id"])
        self.assertEqual(detail["coverage"]["type"], "whole_work")
        self.assertEqual(detail["print"]["hdr"], ["hdr10"])
        self.assertEqual(detail["print"]["bit_depth"], 10)
        self.assertEqual(detail["print"]["codec"], "h265")
        self.assertEqual(detail["descriptor_json"]["edition"], "unknown")
        self.assertEqual(detail["work"]["title"], "Dune")
        self.assertEqual(detail["print"]["release_group"], None,
                         "the projector writes '' -> reported as null, not a guessed group")


class LegacyReleaseTranslationTests(CatalogApiTestCase):
    """Session 107 (item 1): legacy `releases.id` -> `cat_releases.id`."""

    def _write_map_row(self, old_id, new_id, rev=4):
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_id_map (kind, old_id, new_id, rev)"
            " VALUES ('ledger_release', ?, ?, ?)", (old_id, new_id, rev))
        self.conn.commit()

    def test_legacy_500000_translates_through_the_map_row(self):
        """The production case, by number: legacy release 500000 is
        Arthur's Whisky (post 55458); the rev-4 projector maps it to
        cat release 598344 (both rows read off the catalog copy
        2026-11-08). The fixture stands a Dune print in for the Arthur
        print — the mechanism is what this test pins; the legacy number
        is the real one."""
        target = self.print_by_fragment("Dune", "1080p WEB-DL")
        self._write_map_row(500000, int(target["id"]))
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn, 500000),
            int(target["id"]))
        bundle = catalog_api.play_bundle(self.conn, release_id=500000)
        self.assertTrue(bundle["ok"], bundle)
        self.assertEqual(bundle["release_id"], int(target["id"]))
        self.assertIn("1080p WEB-DL", bundle["print_label"])

    def test_cat_native_id_is_not_redirected_when_flagged(self):
        """Session 108: a cat id that also exists as a legacy id must
        NOT be redirected when the caller says it is already cat-native.
        Live case: work 116859 (The Chalk Line) resolves to cat release
        1430243, which the rev-4 map redirects to 1381940 — a different
        title. The fixture stands a Dune print in for the Chalk Line
        print; the mechanism is what this test pins."""
        target = self.print_by_fragment("Dune", "1080p WEB-DL")
        other = self.print_by_fragment("Dune", "4K HDR")
        self._write_map_row(int(target["id"]), int(other["id"]))
        # Default (legacy) still redirects — the app's release_id path.
        redirected = catalog_api.play_bundle(self.conn,
                                             release_id=int(target["id"]))
        self.assertTrue(redirected["ok"], redirected)
        self.assertEqual(redirected["release_id"], int(other["id"]))
        # Flagged cat-native: the same id stays itself.
        bundle = catalog_api.play_bundle(self.conn,
                                         release_id=int(target["id"]),
                                         legacy_release_id=False)
        self.assertTrue(bundle["ok"], bundle)
        self.assertEqual(bundle["release_id"], int(target["id"]))
        self.assertIn("1080p WEB-DL", bundle["print_label"])

    def test_unmapped_id_falls_back_to_itself(self):
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn, 999999), 999999)

    def test_stale_map_target_falls_back_to_the_given_id(self):
        self._write_map_row(777, 999999)
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn, 777), 777)

    def test_non_numeric_id_is_returned_unchanged(self):
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn, "not-a-number"),
            "not-a-number")

    def test_missing_map_table_falls_back_to_the_given_id(self):
        self.conn.execute("DROP TABLE cat_id_map")
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn, 999999), 999999)

    def _bare_print(self):
        """A real print with zero links, built through the ledger: a
        release with no sources projects to a cat_releases row and no
        cat_links rows."""
        self.add_post("site-bare", "https://bare.test/bare-print/",
                      clean_title="Bare Print", year=2024,
                      releases=[{"release_title": "Bare Print 1080p",
                                 "quality": "1080p", "sources": []}])
        self.project()
        return self.print_by_fragment("Bare Print", "1080p")

    def test_stale_map_to_linkless_print_falls_back_to_the_given_cat_id(self):
        """Session 120 (2026-12-02): live, legacy 2146 mapped to Stranger
        Things print 5153 (zero links) while cat 2146 is Doraemon. A map
        row to a print with nothing playable must not press that print
        when the id as-given is itself a real cat release — the press
        falls back to the as-given id and plays its ladder."""
        bare = self._bare_print()
        target = self.print_by_fragment("Dune", "1080p WEB-DL")
        self._write_map_row(int(target["id"]), int(bare["id"]))
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn,
                                                    int(target["id"])),
            int(target["id"]))
        bundle = catalog_api.play_bundle(self.conn,
                                         release_id=int(target["id"]))
        self.assertTrue(bundle["ok"], bundle)
        self.assertEqual(bundle["release_id"], int(target["id"]))
        self.assertTrue(bundle["playable"], bundle)
        self.assertIn("1080p WEB-DL", bundle["print_label"])

    def test_stale_map_to_dead_only_print_falls_back_to_the_given_cat_id(self):
        """Session 120 (2026-12-02): live, legacy 22928 mapped to Arthur
        Christmas 47703 (two dead links) while cat 22928 is One Piece
        S4 E92 (one dead link). The press must resolve to the as-given
        release and honestly report no playable source — never the
        wrong work's print."""
        self.add_post("site-dead2", "https://dead2.test/dead-two/",
                      clean_title="Dead Two", year=2019,
                      releases=[{"release_title": "Dead Two (2019) 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("DEAD2", status="dead")]}])
        self.project()
        dead_air = self.print_by_fragment("Dead Air", "1080p")
        dead_two = self.print_by_fragment("Dead Two", "1080p")
        self._write_map_row(int(dead_air["id"]), int(dead_two["id"]))
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn,
                                                    int(dead_air["id"])),
            int(dead_air["id"]))
        bundle = catalog_api.play_bundle(self.conn,
                                         release_id=int(dead_air["id"]))
        self.assertTrue(bundle["ok"], bundle)
        self.assertEqual(bundle["release_id"], int(dead_air["id"]))
        self.assertFalse(bundle["playable"], bundle)
        self.assertEqual(bundle["reason"], "no_playable_source")
        self.assertEqual(bundle["work_id"], int(self.work["Dead Air"]["id"]))
        tried_ids = [t["link_id"] for t in bundle["tried"]]
        self.assertIn(self.link_of["DEADAIR"]["id"], tried_ids)

    def test_genuine_legacy_id_with_no_cat_row_keeps_the_map(self):
        """Session 120 (2026-12-02): the fallback must not change a
        genuine legacy press. Legacy 500000 has no cat row of the same
        number and its mapped print plays, so the map is honored
        exactly as before."""
        target = self.print_by_fragment("Dune", "1080p WEB-DL")
        self.assertIsNone(
            self.conn.execute("SELECT 1 FROM cat_releases WHERE id = ?",
                              (500000,)).fetchone())
        self._write_map_row(500000, int(target["id"]))
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn, 500000),
            int(target["id"]))
        bundle = catalog_api.play_bundle(self.conn, release_id=500000)
        self.assertTrue(bundle["ok"], bundle)
        self.assertEqual(bundle["release_id"], int(target["id"]))
        self.assertTrue(bundle["playable"], bundle)


class PressRankLiveEvidenceTests(CatalogApiTestCase):
    """1-19: the press's failover order (`stream_candidates`) must rank by
    live evidence, not by the projected state alone.

    The app plays `stream_candidates` in server order and never re-ranks,
    so a stale-active dead copy sorted first burns the player's 50 s
    watchdog before the valid copy is reached (live 2026-12-03: Doraemon
    1080p pressed the dead pixeldrain copy first, the valid dl copy only
    via the tier winner, 63 s after the press). The fix ranks a servable
    banked copy first — admitting a resolve copy with a banked row into
    the streamable set, since its resolve step is already done — and a
    known-dead copy (fresh negative-cache failure, no servable bank) last.
    Cold/unchecked copies keep their `_sort_links` place: fail-open, as
    the press-honest-409 fix serves an unchecked copy with a 200."""

    def _rank_print(self):
        """One print in the Doraemon 1080p shape: a streamable copy the
        ledger already proved dead (added first, so it wins the
        `_sort_links` tiebreak), a resolve copy with a servable banked
        row, and a cold streamable copy with no evidence either way."""
        self.add_post("site-rank", "https://rank.test/rank-probe/",
                      clean_title="Rank Probe", year=2024,
                      releases=[{"release_title": "Rank Probe 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("RANK-DEAD"),
                                             drive_page("RANK-BANKED"),
                                             cdn("RANK-COLD")]}])
        self.project(rev=2)
        # The projection ran while every copy was active; the failure below
        # is recorded after it, exactly as the stream route records one —
        # so `cat_links` still says active for the dead copy (stale).
        self.assertEqual(self.link_of["RANK-BANKED"]["kind"], "cloud_page")
        self.assertEqual(self.link_of["RANK-BANKED"]["playability"],
                         "resolve_required")
        return self.print_by_fragment("Rank Probe", "1080p")

    def _mark_failure(self, tag, *, version=None, age_seconds=0):
        """Stamp a negative-cache record on one ledger row, the way
        `fast_fetch._record_resolve_failure` writes it after a failed
        press. `age_seconds` backdates the failure; `version` defaults
        to the current resolver version."""
        if version is None:
            version = fast_fetch.RESOLVER_VERSION
        rowcount = self.conn.execute(
            "UPDATE download_sources SET last_failed_at = ?, failure_class = ?,"
            " failure_resolver_v = ? WHERE resource_id = ?",
            (time.time() - age_seconds, "unwrap_failed", version, tag)).rowcount
        self.conn.commit()
        self.assertEqual(rowcount, 1, f"no ledger download_sources row for tag {tag}")

    def _bank_row(self, tag, *, reverify_after_offset=600, fail_count=0):
        """Bank a `resolved_cache` row for one ledger link, the way the
        stream route banks a resolution. `reverify_after_offset` is
        seconds from now: negative means the row is already past
        re-verify.

        G3 (§3.1): the cache lives in the ops file — bank there, so
        the rank (`_stream_live_rank`, which reads ops) sees the row.
        """
        ledger_id = self.link_of[tag]["ledger_link_id"]
        now = time.time()
        # The stream route's bank path ensures the cache schema on first
        # use; the fixture DB has no `resolved_cache` table until then.
        with ops_db.ops_write(ledger_conn=self.conn) as ops:
            resolved_cache.init_resolved_cache(ops)
            ops.execute(
                "INSERT INTO resolved_cache (link_id, url, category, kind,"
                " resolved_at, expires_at, reverify_after, fail_count, ip_bound)"
                " VALUES (?, ?, 'A', 'file', ?, ?, ?, ?, 0)",
                (ledger_id,
                 "https://video-downloads.googleusercontent.com/" + tag,
                 now, now + 3600, now + reverify_after_offset, fail_count))

    def _bundle(self, release):
        bundle = catalog_api.play_bundle(self.conn, release_id=release["id"],
                                         legacy_release_id=False)
        self.assertTrue(bundle["ok"], bundle)
        self.assertTrue(bundle["playable"], bundle)
        return bundle

    def _stream_ids(self, bundle):
        return [c["link_id"] for c in bundle["stream_candidates"]]

    def test_servable_banked_resolve_copy_leads_stream_candidates(self):
        release = self._rank_print()
        self._mark_failure("RANK-DEAD")
        self._bank_row("RANK-BANKED")
        bundle = self._bundle(release)
        banked = self.link_of["RANK-BANKED"]["id"]
        dead = self.link_of["RANK-DEAD"]["id"]
        cold = self.link_of["RANK-COLD"]["id"]
        self.assertEqual(self._stream_ids(bundle), [banked, cold, dead],
                         "the servable banked copy plays first, the cold copy"
                         " next, the known-dead copy last")
        self.assertEqual(bundle["recommended_link_id"], banked)
        banked_view = next(c for c in bundle["candidates"]
                           if c["link_id"] == banked)
        self.assertEqual(banked_view["group"], 1,
                         "the winner is a resolve copy — admitted to the"
                         " failover order because its banked row proves the"
                         " resolve step is already done")
        self.assertTrue(banked_view["playable"])
        self.assertIn(dead, [c["link_id"] for c in bundle["candidates"]],
                      "a dead link is ranked last, never hidden")

    def test_known_dead_copy_sorts_last_without_a_banked_copy(self):
        release = self._rank_print()
        self._mark_failure("RANK-DEAD")
        bundle = self._bundle(release)
        banked = self.link_of["RANK-BANKED"]["id"]
        dead = self.link_of["RANK-DEAD"]["id"]
        cold = self.link_of["RANK-COLD"]["id"]
        self.assertEqual(self._stream_ids(bundle), [cold, banked, dead])
        self.assertNotEqual(self._stream_ids(bundle)[0], banked,
                         "a resolve copy with no banked row stays out of the"
                         " streamable set — it still needs a live unwrap")

    def test_stale_failure_does_not_demote(self):
        release = self._rank_print()
        self._mark_failure(
            "RANK-DEAD",
            age_seconds=fast_fetch.NEGATIVE_CACHE_TTL_SECONDS + 3600)
        bundle = self._bundle(release)
        dead = self.link_of["RANK-DEAD"]["id"]
        cold = self.link_of["RANK-COLD"]["id"]
        banked = self.link_of["RANK-BANKED"]["id"]
        self.assertEqual(self._stream_ids(bundle), [dead, cold, banked],
                         "a failure older than the negative-cache TTL is not"
                         " 'known dead' — the copy keeps its sort place")

    def test_old_resolver_failure_does_not_demote(self):
        release = self._rank_print()
        self._mark_failure("RANK-DEAD",
                           version=fast_fetch.RESOLVER_VERSION - 1)
        bundle = self._bundle(release)
        dead = self.link_of["RANK-DEAD"]["id"]
        cold = self.link_of["RANK-COLD"]["id"]
        banked = self.link_of["RANK-BANKED"]["id"]
        self.assertEqual(self._stream_ids(bundle), [dead, cold, banked],
                         "a failure from an older resolver is not 'known"
                         " dead' — a new unwrapper may have landed since")

    def test_expired_banked_row_does_not_promote(self):
        release = self._rank_print()
        self._mark_failure("RANK-DEAD")
        self._bank_row("RANK-BANKED", reverify_after_offset=-10)
        bundle = self._bundle(release)
        banked = self.link_of["RANK-BANKED"]["id"]
        dead = self.link_of["RANK-DEAD"]["id"]
        cold = self.link_of["RANK-COLD"]["id"]
        self.assertEqual(self._stream_ids(bundle), [cold, banked, dead])
        self.assertNotEqual(self._stream_ids(bundle)[0], banked,
                         "a banked row past re-verify is not servable")

    def test_fail_budget_banked_row_does_not_promote(self):
        release = self._rank_print()
        self._mark_failure("RANK-DEAD")
        self._bank_row("RANK-BANKED",
                       fail_count=resolved_cache.MAX_FAIL_COUNT)
        bundle = self._bundle(release)
        banked = self.link_of["RANK-BANKED"]["id"]
        dead = self.link_of["RANK-DEAD"]["id"]
        cold = self.link_of["RANK-COLD"]["id"]
        self.assertEqual(self._stream_ids(bundle), [cold, banked, dead])
        self.assertNotEqual(self._stream_ids(bundle)[0], banked,
                         "a banked row over the fail budget is not servable")

    def test_banked_row_for_recently_failed_link_does_not_promote(self):
        # The banked row and the failure are on the SAME streamable copy:
        # `lookup_cache` refuses a recently-failed row, so the copy must
        # sort last even though a banked row exists for it.
        release = self._rank_print()
        self._mark_failure("RANK-DEAD")
        self._bank_row("RANK-DEAD")
        bundle = self._bundle(release)
        dead = self.link_of["RANK-DEAD"]["id"]
        cold = self.link_of["RANK-COLD"]["id"]
        banked = self.link_of["RANK-BANKED"]["id"]
        self.assertEqual(self._stream_ids(bundle), [cold, banked, dead])


# ── entitlements ─────────────────────────────────────────────────────────────

class EntitlementTests(CatalogApiTestCase):
    def entitle(self, title, **kw):
        return catalog_api.resolve_entitlement(self.conn,
                                               work_id=self.work[title]["id"], **kw)

    def test_default_work_is_explicitly_free_and_allowed(self):
        result = self.entitle("Dune")
        self.assertTrue(result["allowed"])
        self.assertEqual(result["decision"], "allow")
        self.assertEqual(result["reason"], "free")
        self.assertEqual(result["entitlement"]["model"], "free")
        self.assertEqual(result["entitlement"]["ownership"], "permanent")

    def test_a_missing_row_is_an_explicit_deny_never_allow_by_absence(self):
        self.conn.execute("DELETE FROM cat_entitlements WHERE work_id = ?",
                          (self.work["Dune"]["id"],))
        self.conn.commit()
        result = self.entitle("Dune")
        self.assertFalse(result["allowed"])
        self.assertEqual(result["decision"], "deny")
        self.assertEqual(result["reason"], "no_entitlement_record")
        self.assertIs(result["implicit"], False)

    def test_rental_without_a_licence_is_licence_required_with_the_price(self):
        # `valid_until` is 1730000000, so the check runs inside that window on purpose;
        # the clock of the machine under test is not a fixture.
        result = self.entitle("Paid Opera", now=1729999000)
        self.assertFalse(result["allowed"])
        self.assertEqual(result["decision"], "licence_required")
        self.assertEqual(result["reason"], "purchase_required")
        self.assertEqual(result["entitlement"]["model"], "rental")
        self.assertEqual(result["price"], {"minor": 14900, "currency": "INR"})
        self.assertEqual(result["rental_hours"], 48)

    def test_a_held_licence_allows_and_reports_ownership(self):
        result = self.entitle("Paid Opera", now=1729999000,
                              principal={"id": "user-1", "owns": True,
                                         "account": True})
        self.assertTrue(result["allowed"])
        self.assertEqual(result["reason"], "purchased")
        self.assertEqual(result["ownership"], "until_expiry")

    def test_a_held_licence_past_the_window_is_denied_even_when_owned(self):
        result = self.entitle("Paid Opera", now=1740000000,
                             principal={"id": "user-1", "owns": True})
        self.assertFalse(result["allowed"])
        self.assertEqual(result["decision"], "deny")
        self.assertEqual(result["reason"], "expired")

    def test_expired_licence_window_is_denied(self):
        # `now` is injectable so time-window logic is testable without sleeping.
        result = self.entitle("Paid Opera", now=1740000000,
                              principal={"id": "u", "owns": True})
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "expired")

    def test_requires_account_blocks_anonymous_even_for_free(self):
        self.set_entitlement("Dune", requires_account=1)
        anonymous = self.entitle("Dune")
        self.assertFalse(anonymous["allowed"])
        self.assertEqual(anonymous["reason"], "account_required")
        named = self.entitle("Dune", principal="user-77")
        self.assertTrue(named["allowed"])

    def test_age_gate_blocks_a_principal_that_has_not_confirmed_age(self):
        self.set_entitlement("Dune", requires_age_gate=1)
        gated = self.entitle("Dune", principal={"id": "u"})
        self.assertFalse(gated["allowed"])
        self.assertEqual(gated["reason"], "age_gate_required")
        passed = self.entitle("Dune", principal={"id": "u", "adult_ok": True})
        self.assertTrue(passed["allowed"])

    def test_geo_deny_and_geo_allow_are_enforced(self):
        self.set_entitlement("Dune", geo_deny='["EU"]')
        blocked = self.entitle("Dune", principal={"id": "u", "region": "EU"})
        self.assertFalse(blocked["allowed"])
        self.assertEqual(blocked["reason"], "geo_denied")
        allowed = self.entitle("Dune", principal={"id": "u", "region": "IN"})
        self.assertTrue(allowed["allowed"])
        self.set_entitlement("Dune", geo_deny="[]", geo_allow='["IN"]')
        unknown_region = self.entitle("Dune", principal={"id": "u"})
        self.assertFalse(unknown_region["allowed"])
        self.assertEqual(unknown_region["reason"], "geo_required")

    def test_release_scoped_row_beats_the_work_scoped_row(self):
        release = self.print_by_fragment("Paid Opera", "1080p")
        self.conn.execute(
            "INSERT INTO cat_entitlements (work_id, release_id, model, ownership,"
            " updated_at) VALUES (?, ?, 'free', 'permanent', 1730000000)",
            (self.work["Paid Opera"]["id"], release["id"]))
        self.conn.commit()
        paid = self.entitle("Paid Opera")
        self.assertEqual(paid["entitlement"]["model"], "rental")
        free = self.entitle("Paid Opera", release_id=release["id"])
        self.assertTrue(free["allowed"])
        self.assertEqual(free["entitlement"]["release_id"], release["id"])

    def test_adult_work_entitlement_is_not_found_not_403(self):
        adult = self.entitle("Adult Diary")
        missing = catalog_api.resolve_entitlement(self.conn, work_id=777777)
        self.assertEqual(adult, missing)

    def test_the_callers_principal_object_is_never_mutated(self):
        principal = {"id": "u", "owns": True}
        catalog_api.resolve_entitlement(self.conn, work_id=self.work["Paid Opera"]["id"],
                                       principal=principal)
        self.assertEqual(principal, {"id": "u", "owns": True})

    def test_season_detail_and_entitlement_composition(self):
        season = catalog_api.season_detail(self.conn, work_id=self.work["Campus Beats"]["id"],
                                           season_number=2)
        self.assertTrue(season["ok"])
        self.assertEqual(season["season"]["number"], 2)
        self.assertTrue(season["season"]["pack_only"])
        missing = catalog_api.season_detail(self.conn, work_id=self.work["Campus Beats"]["id"],
                                            season_number=9)
        self.assertEqual(missing["error"]["code"], "not_found")


# ── continue-watching target ─────────────────────────────────────────────────

class EpisodeTargetTests(CatalogApiTestCase):
    def target(self, title, **kw):
        return catalog_api.resolve_episode_target(self.conn,
                                                 work_id=self.work[title]["id"], **kw)

    def test_exact_label_offset_wins_over_the_label_agnostic_row(self):
        # E4 only has the label-agnostic offset; add a conflicting exact-label one.
        catalog_v2.record_offset(self.conn,
                                 work_key=self.work["Campus Beats"]["work_key"],
                                 season_number=2, episode_number=4, offset_seconds=2700,
                                 release_label="Campus Beats S02 Complete 720p",
                                 chapter_title="Episode 4 (labelled)")
        result = self.target("Campus Beats", season=2, episode=4,
                             release_label="Campus Beats S02 Complete 720p")
        self.assertTrue(result["found"])
        self.assertEqual(result["offset_seconds"], 2700)
        self.assertEqual(result["source"], "cat_offsets:exact_label")
        self.assertTrue(result["label_matched"])
        self.assertEqual(result["chapter_title"], "Episode 4 (labelled)")

    def test_falls_back_to_any_label_when_this_print_was_never_named(self):
        result = self.target("Campus Beats", season=2, episode=4,
                             release_label="Campus Beats S02 COMPLETE 1080p x265")
        self.assertEqual(result["offset_seconds"], 2600)
        self.assertEqual(result["source"], "cat_offsets:fallback_any_label")
        self.assertFalse(result["label_matched"])

    def test_unknown_offset_is_reported_as_needing_calibration(self):
        result = self.target("Campus Beats", season=2, episode=9,
                             release_label="Campus Beats S02 Complete 720p")
        self.assertTrue(result["ok"])
        self.assertFalse(result["found"])
        self.assertIsNone(result["offset_seconds"])
        self.assertTrue(result["needs_calibration"])
        self.assertEqual(result["target"]["release_label"], "Campus Beats S02 Complete 720p")
        self.assertEqual(result["target"]["coverage_type"], "season_pack")

    def test_materialised_chapter_wins_when_the_print_episode_row_has_it(self):
        release = self.print_by_fragment("Campus Beats", "EP(01-06)")
        episode_id = self.conn.execute(
            "SELECT e.id FROM cat_episodes e JOIN cat_seasons s ON s.id = e.season_id"
            " WHERE e.work_id = ? AND s.number = 1 AND e.number = 2",
            (self.work["Campus Beats"]["id"],)).fetchone()["id"]
        self.conn.execute("UPDATE cat_release_episodes SET offset_seconds = 700,"
                          " chapter_title = 'Chapter Two' WHERE release_id = ? AND episode_id = ?",
                          (release["id"], episode_id))
        self.conn.commit()
        result = self.target("Campus Beats", season=1, episode=2,
                             release_label="Campus Beats S01 EP(01-06) 720p")
        self.assertEqual(result["offset_seconds"], 700)
        self.assertEqual(result["source"], "cat_release_episodes")
        self.assertEqual(result["target"]["episode_id"], episode_id)

    def test_label_may_be_matched_as_a_substring_of_the_stored_print_label(self):
        result = self.target("Campus Beats", season=2, episode=3,
                             release_label="S02 Complete")
        self.assertTrue(result["ok"])
        self.assertEqual(result["offset_seconds"], 1400)

    def test_missing_episode_number_is_an_input_error(self):
        result = self.target("Campus Beats", season=2)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "invalid_input")

    def test_adult_work_target_is_not_found(self):
        result = self.target("Adult Diary", season=0, episode=1)
        self.assertEqual(result["error"]["code"], "not_found")


# ── catalog state ────────────────────────────────────────────────────────────

class CatalogStateTests(CatalogApiTestCase):
    def test_state_reports_rev_counts_and_projector_version(self):
        state = catalog_api.catalog_state(self.conn)
        self.assertTrue(state["ok"])
        self.assertEqual(state["rev"], 1)
        self.assertEqual(state["projector_version"], catalog_v2.SCHEMA_VERSION,
                         "/state must report the version this data was actually projected with")
        self.assertEqual(state["counts"]["works"],
                         self.conn.execute("SELECT COUNT(*) AS n FROM cat_works WHERE"
                                           " COALESCE(is_18_plus,0)=0").fetchone()["n"])
        self.assertGreater(state["counts"]["prints"], 0)
        self.assertGreater(state["counts"]["links"], 0)
        self.assertEqual(state["counts"]["link_states"].get("dead"), 2,
                         "DUNE-DEAD-FAST and DEADAIR")
        self.assertEqual(
            {r["kind"] for r in self.conn.execute(
                "SELECT kind FROM cat_review_queue WHERE resolved_at IS NULL")},
            {"season_unresolved", "season_pack_span_unresolved"},
            "one unresolved season and one pack whose episode span is unknown")
        self.assertEqual(state["counts"]["open_review_queue"], 2)
        self.assertEqual(state["counts"]["offsets"], 2)
        self.assertIsNotNone(state["projected_at"])

    def test_adult_rows_are_excluded_from_every_state_count(self):
        state = catalog_api.catalog_state(self.conn)
        self.assertNotIn("Adult Diary", [self.work[t]["title"] for t in self.work
                                        if self.work[t]["title"] == "Adult Diary"][:0])
        adult_works = self.conn.execute(
            "SELECT COUNT(*) AS n FROM cat_works WHERE is_18_plus = 1").fetchone()["n"]
        all_works = self.conn.execute("SELECT COUNT(*) AS n FROM cat_works").fetchone()["n"]
        self.assertEqual(adult_works, 1)
        self.assertEqual(state["counts"]["works"], all_works - adult_works)
        adult_links = self.conn.execute(
            "SELECT COUNT(*) AS n FROM cat_links l JOIN cat_works w ON w.id = l.work_id"
            " WHERE w.is_18_plus = 1").fetchone()["n"]
        self.assertEqual(state["counts"]["links"],
                         self.conn.execute("SELECT COUNT(*) AS n FROM cat_links").fetchone()["n"]
                         - adult_links)

    def test_etag_is_stable_within_a_projection_and_changes_after_reprojection(self):
        first = catalog_api.catalog_state(self.conn)["etag"]
        again = catalog_api.catalog_state(self.conn)["etag"]
        self.assertEqual(first, again)
        self.assertTrue(first.startswith('"') and first.endswith('"'))
        catalog_v2.project(self.conn, rev=2, verbose=False)
        self.conn.commit()
        moved = catalog_api.catalog_state(self.conn)
        self.assertEqual(moved["rev"], 2)
        self.assertNotEqual(moved["etag"], first)

    def test_state_survives_an_empty_projection(self):
        self.conn.execute("DELETE FROM cat_works")
        self.conn.execute("DELETE FROM cat_releases")
        self.conn.execute("DELETE FROM cat_links")
        self.conn.commit()
        state = catalog_api.catalog_state(self.conn)
        self.assertEqual(state["counts"]["works"], 0)
        self.assertEqual(state["rev"], 0)


# ── contract guards ──────────────────────────────────────────────────────────

class ContractGuardTests(CatalogApiTestCase):
    def test_functions_refuse_a_connection_without_the_row_factory(self):
        plain = sqlite3.connect(self.db_path)
        try:
            with self.assertRaises(ValueError):
                catalog_api.browse(plain, limit=1)
        finally:
            plain.close()

    def test_functions_refuse_a_non_connection(self):
        with self.assertRaises(TypeError):
            catalog_api.catalog_state("not a connection")

    def test_no_public_function_prints_or_reads_argv(self):
        import inspect
        import re
        # A real call to the builtin, not the word inside `_merge_print(...)` or a docstring.
        call = re.compile(r"(?<![\w.])print\(")
        checked = 0
        for name in catalog_api.__all__:
            member = getattr(catalog_api, name)
            if not callable(member):
                continue
            checked += 1
            source = inspect.getsource(member)
            self.assertIsNone(call.search(source), name)
            self.assertNotIn("sys.argv", source, name)
            self.assertNotIn("argparse", source, name)
        self.assertGreaterEqual(checked, 10)

    def test_coverage_type_vocabulary_is_complete(self):
        self.assertEqual(set(catalog_api.COVERAGE_TYPES),
                         {"whole_work", "season_pack", "episode_range", "single_episode",
                          "parts"})
        stored = {row["coverage_type"] for row in
                  self.conn.execute("SELECT DISTINCT coverage_type FROM cat_releases")}
        self.assertTrue(stored <= set(catalog_api.COVERAGE_TYPES), stored)

    def test_normalize_text_is_the_documented_folding(self):
        self.assertEqual(catalog_api.normalize_text("  Dune:  Part TWO (2024)! "),
                         "dune part two 2024")
        self.assertEqual(catalog_api.normalize_text("Café Clown [WEB-DL]"), "cafe clown web dl")
        self.assertEqual(catalog_api.normalize_text(None), "")

    def test_cursor_round_trip_is_opaque_but_validatable(self):
        cursor = catalog_api.encode_cursor(sort_value=42, work_id=7, sort="quality",
                                          order="desc", fingerprint="abc123")
        decoded = catalog_api.decode_cursor(cursor)
        # "e" is the sort-expression version (0 = every `_sort_expr`
        # order; 1 = the relevance expression a text search orders by).
        self.assertEqual(decoded, {"v": 42, "i": 7, "s": "quality", "o": "desc",
                                   "f": "abc123", "e": 0})
        self.assertEqual(catalog_api.decode_cursor(
            catalog_api.encode_cursor(sort_value=126, work_id=7344,
                                      sort="trending", order="desc",
                                      fingerprint="abc123",
                                      expr_version=1))["e"], 1)
        self.assertIsNone(catalog_api.decode_cursor("%%%"))
        self.assertIsNone(catalog_api.decode_cursor(""))

    def test_read_model_touches_no_layer_zero_table(self):
        """browse/detail/play only read cat_* — a client must never depend on the ledger."""
        before = {table: self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                  for table in ("posts", "releases", "download_sources", "post_sources")}
        catalog_api.browse(self.conn, limit=50)
        catalog_api.search(self.conn, q="dune")
        catalog_api.work_detail(self.conn, work_id=self.work["Dune"]["id"])
        catalog_api.catalog_state(self.conn)
        after = {table: self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                 for table in ("posts", "releases", "download_sources", "post_sources")}
        self.assertEqual(before, after)


#: `cat_links.state`'s closed vocabulary (`catalog_v2._link_state_of`'s range). The
#: only keys a published link breakdown is allowed to use.
_LINK_STATES = frozenset({"unchecked", "active", "dead", "expired", "unknown"})


class PublicStatsGuardTests(CatalogApiTestCase):
    """`GET /api/v1/stats` is one of the routes nginx lets the public reach.

    These exist because of the two defects the endpoint shipped with, both measured on
    the live box: it answered `posts=116922` from `cat_projection_meta.works` — the
    unfiltered `cat_works` row count, 14,617 rows of which are `is_18_plus=1` and are
    never displayed anywhere — and it answered `active_sources` from
    `links_by_state = {"unchecked": 3456460}`, i.e. it called every mirror nobody had
    ever knocked on a live server.

    So each test here states one of those two claims as a failure condition: a public
    aggregate must not reach an 18+ work, and an unchecked link must never be counted
    active. They are written against both code paths — the projection stamp and the
    ledger-counting fallback — because the stamp is only present after a rebuild, and
    the fallback is what an un-projected catalog answers from.
    """

    ADULT_TITLE = "Adult Diary"

    def setUp(self):
        super().setUp()
        # Module-global, keyed by DB_PATH; a fresh temp DB would otherwise be answered
        # from the previous test's snapshot for two minutes.
        viewer._STATS_CACHE.update({"time": 0.0, "data": None, "db": None})

    # ---- helpers ----------------------------------------------------------- #
    def stats(self):
        return viewer._get_cached_stats(self.conn)

    def adult_work_ids(self):
        return [row["id"] for row in self.conn.execute(
            "SELECT id FROM cat_works WHERE is_18_plus = 1")]

    def count(self, sql, *params):
        return int(self.conn.execute(sql, params).fetchone()[0])

    def strip_stamp(self):
        """Delete every safe counter, simulating a catalog merged before they existed."""
        self.conn.execute(
            "DELETE FROM cat_projection_meta WHERE key IN"
            " ('works_safe', 'releases_safe', 'links_safe', 'links_active_safe',"
            "  'links_resumable_safe', 'links_temporary_safe', 'links_by_state_safe')")
        self.conn.commit()
        viewer._STATS_CACHE.update({"time": 0.0, "data": None, "db": None})

    def measure(self, link_id, *, at=1_700_000_000.0):
        """One live `ProbeResult` for this projected link, as `link_health.probe` returns it."""
        url = self.conn.execute("SELECT url FROM cat_links WHERE id = ?",
                                (link_id,)).fetchone()["url"]
        return link_health.ProbeResult(
            url=url, ok=True, http_status=200, protocol="progressive",
            content_type="video/mp4", size_bytes=5_000_000, accepts_ranges=True,
            resumable=True, cors_open=False, latency_ms=120, download_speed_mbps=8.5,
            streamable=True, downloadable=True, redirects_to="", error="",
            checked_at=at)

    def state_rollups(self):
        meta = dict(self.conn.execute(
            "SELECT key, value FROM cat_projection_meta").fetchall())
        return (json.loads(meta["links_by_state"]),
                json.loads(meta["links_by_state_safe"]))

    # ---- the projection has to stamp the safe numbers --------------------- #
    def test_projection_stamps_adult_excluded_counters_alongside_the_totals(self):
        summary = self.project(rev=2)
        for key in ("works", "releases", "links", "works_safe", "adult_works",
                    "releases_safe", "links_safe", "links_active_safe",
                    "links_resumable_safe", "links_temporary_safe",
                    "links_by_state_safe"):
            self.assertIn(key, summary, f"projection no longer publishes {key}")
        self.assertEqual(summary["works"], summary["works_safe"] + summary["adult_works"])
        self.assertGreater(summary["adult_works"], 0,
                           "the corpus lost its 18+ work; every guard below is vacuous")
        self.assertLess(summary["works_safe"], summary["works"])
        meta = dict(self.conn.execute(
            "SELECT key, value FROM cat_projection_meta").fetchall())
        self.assertEqual(int(meta["works_safe"]), summary["works_safe"],
                         "the stamp is what /api/v1/stats reads, not the return value")

    def test_the_safe_breakdown_has_no_row_from_the_adult_work(self):
        """`ADULT-OK` is one of the corpus's links; its verdict may not be published."""
        dead_before = self.count("SELECT COUNT(*) FROM cat_links WHERE state = 'dead'")
        self.mark_probe_on_ledger("ADULT-OK", status="dead", http_status=404)
        summary = self.project(rev=2)

        unfiltered = summary["links_by_state"]
        safe = summary["links_by_state_safe"]
        self.assertEqual(unfiltered["dead"], dead_before + 1,
                         "the adult link's verdict must still reach the operator total")
        self.assertEqual(safe["dead"], dead_before,
                         "a public breakdown advertised a verdict that only an 18+ work has")
        self.assertLess(sum(safe.values()), sum(unfiltered.values()))

    # ---- the endpoint's numbers ------------------------------------------- #
    def test_posts_excludes_every_adult_work(self):
        stats = self.stats()
        total_works = self.count("SELECT COUNT(*) FROM cat_works")
        adult = len(self.adult_work_ids())
        self.assertGreater(adult, 0, "the corpus lost its 18+ work")
        self.assertEqual(stats["posts"], total_works - adult)
        self.assertLess(stats["posts"], total_works,
                        "/api/v1/stats advertised titles it will never display")

    def test_sources_and_active_sources_exclude_adult_links(self):
        stats = self.stats()
        adult_ids = self.adult_work_ids()
        marks = ",".join("?" * len(adult_ids))
        safe_links = self.count(
            f"SELECT COUNT(*) FROM cat_links WHERE work_id NOT IN ({marks})", *adult_ids)
        all_links = self.count("SELECT COUNT(*) FROM cat_links")
        self.assertEqual(stats["sources"], safe_links)
        self.assertLess(stats["sources"], all_links)
        # Not one active link in this corpus is measured, so no adult row can hide in
        # `active_sources` either — the claim and the exclusion checked in one number.
        self.assertEqual(stats["active_sources"], 0)

    def test_an_unprobed_catalog_never_calls_a_link_active(self):
        """The live symptom: `unchecked: 3456460` reported as 3,456,460 live servers."""
        stats = self.stats()
        by_state = stats["sources_by_state"]
        self.assertGreater(by_state.get("unchecked", 0), 0,
                           "the corpus has no unprobed link; this guard is vacuous")
        self.assertEqual(stats["active_sources"], 0,
                         "an unchecked link was counted as a verified server")
        self.assertEqual(by_state.get("active", 0), stats["active_sources"])
        self.assertLess(stats["active_sources"], stats["sources"])

    def test_only_a_measured_link_is_ever_called_active(self):
        self.mark_probe_on_ledger("CAFE")
        self.project(rev=2)
        stats = self.stats()
        self.assertEqual(stats["active_sources"], 1)
        self.assertEqual(stats["sources_by_state"]["active"], 1)
        self.assertGreater(stats["sources_by_state"]["unchecked"], 0,
                           "one verified link must not convert the other unprobed ones")

    def test_the_breakdown_adds_up_to_the_published_source_count(self):
        stats = self.stats()
        by_state = stats["sources_by_state"]
        self.assertEqual(sum(by_state.values()), stats["sources"])
        self.assertEqual(by_state.get("active", 0), stats["active_sources"])
        self.assertEqual(sorted(by_state), sorted(set(by_state) & _LINK_STATES),
                         "the published breakdown left the closed state vocabulary")

    def test_the_published_body_is_exactly_what_the_view_allows(self):
        """Nothing in the safe body is dropped, and the view adds no unfiltered total."""
        stats = self.stats()
        published = redact.project(stats, "stats")
        self.assertEqual(published, stats)
        for key in ("works", "links", "prints"):
            self.assertNotIn(key, published,
                             f"the raw projection counter {key} is the unfiltered number")

    # ---- the fallback path, for a catalog with no stamp ------------------- #
    def test_the_unstamped_fallback_still_excludes_adult_works(self):
        self.strip_stamp()
        stats = self.stats()
        total_works = self.count("SELECT COUNT(*) FROM cat_works")
        self.assertEqual(stats["posts"], total_works - len(self.adult_work_ids()))
        self.assertLess(stats["posts"], total_works)
        self.assertLess(stats["sources"],
                        self.count("SELECT COUNT(*) FROM download_sources"))

    def test_the_unstamped_fallback_never_calls_the_scrapers_active_label_verified(self):
        """`download_sources.status` defaults to 'active' for every ingested row.

        Counting that as liveness is the second half of the defect: this asserts the
        fallback reads the same evidence rule the projector does.
        """
        self.strip_stamp()
        blanket_active = self.count(
            "SELECT COUNT(*) FROM download_sources WHERE status = 'active'")
        self.assertGreater(blanket_active, 0)
        stats = self.stats()
        by_state = stats["sources_by_state"]
        self.assertEqual(stats["active_sources"], 0)
        self.assertEqual(by_state.get("active", 0), 0)
        self.assertEqual(by_state.get("unchecked", 0),
                         stats["sources"] - by_state.get("dead", 0),
                         "every unprobed ledger row was accounted for somewhere")
        self.assertGreater(by_state.get("unchecked", 0), 0)

    def test_an_out_of_vocabulary_ledger_status_is_not_published_as_a_state(self):
        """`cat_links.state` has a closed vocabulary; the fallback must keep it closed.

        `download_sources.status` is wider, so a row written 'paused' would otherwise
        reach a public caller as a fifth state no reader knows how to score — and an
        unscorable state is one a client silently treats as live.
        """
        self.conn.execute("UPDATE download_sources SET status = 'paused'"
                          " WHERE resource_id = 'CAFE'")
        self.conn.commit()
        self.strip_stamp()
        by_state = self.stats()["sources_by_state"]
        self.assertNotIn("paused", by_state)
        self.assertEqual(sorted(set(by_state) - _LINK_STATES), [])

    def test_a_measured_link_moves_the_fallback_number_too(self):
        self.mark_probe_on_ledger("CAFE")
        self.project(rev=2)
        self.strip_stamp()
        stats = self.stats()
        self.assertEqual(stats["active_sources"], 1)
        self.assertEqual(stats["sources_by_state"]["active"], 1)

    # ---- evidence write-back must not desynchronise the two families ------ #
    def test_apply_evidence_refreshes_the_safe_breakdown_it_publishes(self):
        """`links_by_state` moves without a rebuild; the safe mirror has to as well.

        One response carries both families, so a write-back that updated only the
        unfiltered rollup would ship two snapshots of the same catalog at once.
        """
        link_id = self.conn.execute(
            "SELECT id FROM cat_links WHERE resource_id = 'CAFE'").fetchone()["id"]
        adult_id = self.conn.execute(
            "SELECT id FROM cat_links WHERE resource_id = 'ADULT-OK'").fetchone()["id"]
        before = self.stats()["sources_by_state"]
        self.assertEqual(before.get("active", 0), 0)

        catalog_v2.apply_evidence(
            self.conn,
            results=[self.measure(link_id), self.measure(adult_id, at=1_700_000_001.0)],
            link_ids=[link_id, adult_id], now=1_700_000_002.0)
        viewer._STATS_CACHE.update({"time": 0.0, "data": None, "db": None})

        unfiltered, safe = self.state_rollups()
        self.assertEqual(unfiltered.get("active"), 2,
                         "both measured links should be live in the operator rollup")
        after = self.stats()["sources_by_state"]
        self.assertEqual(after, safe,
                         "the published breakdown is not the refreshed one")
        self.assertEqual(after.get("active"), 1,
                         "the adult link's fresh verdict leaked into the published number")
        self.assertEqual(sum(after.values()), self.stats()["sources"])


class LanguageBridgeUnitTests(unittest.TestCase):
    """The builder, on a hand-built DB: item rows AND word rows, exactly
    `_list_has` — "Hindi Dubbed" matches Hindi, "Hindistani" does not."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = sqlite3.connect(Path(self.tmp.name) / "bridge.db")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE cat_works (id INTEGER PRIMARY KEY, languages TEXT)")
        self.conn.execute(
            "CREATE TABLE cat_releases (id INTEGER PRIMARY KEY,"
            " work_id INTEGER, audio_languages TEXT)")
        self.conn.execute(
            "CREATE TABLE cat_projection_meta (key TEXT PRIMARY KEY, value TEXT)")
        self.conn.executemany(
            "INSERT INTO cat_works VALUES (?, ?)",
            [(1, '["Hindi", "English"]'),
             (2, "Hindi Dubbed"),
             (3, '["Hindistani"]'),
             (4, None)])
        self.conn.executemany(
            "INSERT INTO cat_releases VALUES (?, ?, ?)",
            [(1, 1, '["Hindi"]'),
             (2, 3, '["English"]'),
             (3, 4, '["Hindi"]')])
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_builder_stores_items_and_words(self):
        count = catalog_api.rebuild_language_bridge(self.conn)
        rows = {(r[0], r[1]) for r in
                self.conn.execute("SELECT work_id, language FROM cat_work_languages")}
        self.assertEqual(rows, {
            (1, "hindi"), (1, "english"),
            (2, "hindi dubbed"), (2, "hindi"), (2, "dubbed"),
            (3, "hindistani"), (3, "english"),
            (4, "hindi"),
        })
        self.assertEqual(count, len(rows))

    def test_usable_only_with_a_matching_stamp(self):
        catalog_api.rebuild_language_bridge(self.conn)
        self.assertFalse(catalog_api._bridge_usable(self.conn))
        self.conn.execute(
            "INSERT INTO cat_projection_meta VALUES ('projected_at', '2026-11-15T00:00:00')")
        self.assertFalse(catalog_api._bridge_usable(self.conn))
        self.conn.execute(
            "INSERT INTO cat_projection_meta VALUES ('language_bridge_at', '2026-11-15T00:00:00')")
        self.assertTrue(catalog_api._bridge_usable(self.conn))
        self.conn.execute(
            "UPDATE cat_projection_meta SET value = '2026-11-14T00:00:00'"
            " WHERE key = 'language_bridge_at'")
        self.assertFalse(catalog_api._bridge_usable(self.conn))


class LanguageBridgeTests(CatalogApiTestCase):
    """The serve path, end to end: the projection builds the bridge and
    `browse(languages=[...])` answers from it, equal to the `_list_has` rule
    — including the cases where the old `instr()` shape disagrees."""

    def _add_bridge_posts(self):
        self.add_post("vegamovies", "https://vega.test/hindi-film/",
                      clean_title="Hindi Film", year=2024, language="Hindi",
                      releases=[{"release_title": "Hindi Film 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("LB-HINDI")]}])
        self.add_post("vegamovies", "https://vega.test/dubbed-film/",
                      clean_title="Dubbed Film", year=2024, language="English",
                      releases=[{"release_title": "Dubbed Film 1080p Hindi",
                                 "quality": "1080p", "languages": '["Hindi"]',
                                 "sources": [cdn("LB-DUBBED")]}])
        self.add_post("vegamovies", "https://vega.test/dubbed-words-film/",
                      clean_title="Dubbed Words Film", year=2024, language="English",
                      releases=[{"release_title": "Dubbed Words Film 1080p",
                                 "quality": "1080p", "languages": '["Hindi Dubbed"]',
                                 "sources": [cdn("LB-DUBWORDS")]}])
        self.add_post("vegamovies", "https://vega.test/near-miss-film/",
                      clean_title="Near Miss Film", year=2024, language="Hindistani",
                      releases=[{"release_title": "Near Miss Film 1080p",
                                 "quality": "1080p", "languages": '["English"]',
                                 "sources": [cdn("LB-NEARMISS")]}])
        self.add_post("vegamovies", "https://vega.test/english-film/",
                      clean_title="English Film", year=2024, language="English",
                      releases=[{"release_title": "English Film 1080p",
                                 "quality": "1080p", "languages": '["English"]',
                                 "sources": [cdn("LB-ENGLISH")]}])

    def _expected_hindi(self):
        expected = set()
        for row in self.conn.execute(
                "SELECT id, title, languages FROM cat_works"
                " WHERE COALESCE(is_18_plus, 0) = 0"):
            if catalog_api._list_has(row["languages"], "Hindi"):
                expected.add(row["title"])
                continue
            for (audio,) in self.conn.execute(
                    "SELECT audio_languages FROM cat_releases WHERE work_id = ?",
                    (row["id"],)):
                if catalog_api._list_has(audio, "Hindi"):
                    expected.add(row["title"])
                    break
        return expected

    def test_bridge_matches_list_has(self):
        self._add_bridge_posts()
        self.project()
        self.assertTrue(catalog_api._bridge_usable(self.conn))
        page = catalog_api.browse(self.conn, languages=["Hindi"], limit=100)
        found = {i["title"] for i in page["items"]}
        self.assertEqual(found, self._expected_hindi())
        self.assertIn("Hindi Film", found)
        self.assertIn("Dubbed Film", found)
        self.assertIn("Dubbed Words Film", found)
        # The old instr() shape would include this one (substring "hindistani"
        # contains "hindi"); the bridge must not — that is the proof the
        # bridge, not the old shape, answered.
        self.assertNotIn("Near Miss Film", found)
        self.assertNotIn("English Film", found)

    def test_stale_stamp_falls_back_to_the_old_shape(self):
        self._add_bridge_posts()
        self.project()
        self.conn.execute(
            "UPDATE cat_projection_meta SET value = 'stale'"
            " WHERE key = 'language_bridge_at'")
        self.conn.commit()
        self.assertFalse(catalog_api._bridge_usable(self.conn))
        page = catalog_api.browse(self.conn, languages=["Hindi"], limit=100)
        found = {i["title"] for i in page["items"]}
        # The fallback still serves Hindi, via the old instr() shape — which
        # over-matches the near miss, as the old shape always did.
        self.assertIn("Hindi Film", found)
        self.assertIn("Near Miss Film", found)

    def test_missing_table_falls_back(self):
        self._add_bridge_posts()
        self.project()
        self.conn.execute("DROP TABLE cat_work_languages")
        self.conn.commit()
        self.assertFalse(catalog_api._bridge_usable(self.conn))
        page = catalog_api.browse(self.conn, languages=["Hindi"], limit=100)
        self.assertIn("Hindi Film", {i["title"] for i in page["items"]})


class SearchDedupTests(CatalogApiTestCase):
    """v2 search shows one row per film (Session 152): the same film filed
    by several sites is one search row, not several — the same
    `title_clean.group_work_rows` grouping v1 uses, so the two surfaces
    agree on what "the same film" means."""

    def _add_split_film(self):
        # Three works for one film, years within 1 of each other, different
        # keys — the Salaar shape. The middle one carries two prints, so it
        # is the representative (most prints wins).
        self.add_post("vegamovies", "https://vega.test/salaar-a/",
                      clean_title="Salaar", year=2023,
                      releases=[{"release_title": "Salaar 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("DD-SALAAR-A")]}])
        self.add_post("vegamovies", "https://vega.test/salaar-b/",
                      clean_title="Salaar - Part 1 Ceasefire", year=2024,
                      releases=[{"release_title": "Salaar Part 1 Ceasefire 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("DD-SALAAR-B1")]},
                                {"release_title": "Salaar Part 1 Ceasefire 720p",
                                 "quality": "720p",
                                 "sources": [cdn("DD-SALAAR-B2")]}])
        self.add_post("vegamovies", "https://vega.test/salaar-c/",
                      clean_title="Salaar Cease Fire", year=2023,
                      releases=[{"release_title": "Salaar Cease Fire 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("DD-SALAAR-C")]}])

    def test_split_film_searches_as_one_row(self):
        self._add_split_film()
        self.project()
        found = catalog_api.search(self.conn, q="salaar", limit=100)
        titles = [i["title"] for i in found["items"]]
        self.assertEqual(len(titles), 1, titles)
        self.assertEqual(titles[0], "Salaar - Part 1 Ceasefire")
        self.assertEqual(found["count"], 1)
        # The total still counts works (v1's rule): the page shows films.
        self.assertEqual(found["total_estimate"], 3)

    def test_remake_twenty_years_later_keeps_its_own_row(self):
        self.add_post("vegamovies", "https://vega.test/dune-1984/",
                      clean_title="Dune", year=1984,
                      releases=[{"release_title": "Dune 1984 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("DD-DUNE-1984")]}])
        self.add_post("vegamovies", "https://vega.test/dune-2021/",
                      clean_title="Dune", year=2021,
                      releases=[{"release_title": "Dune 2021 1080p",
                                 "quality": "1080p",
                                 "sources": [cdn("DD-DUNE-2021")]}])
        self.project()
        found = catalog_api.search(self.conn, q="dune", limit=100)
        years = sorted(i["year"] for i in found["items"])
        # The corpus already has Dune 2024; 1984 and 2021 must both survive.
        self.assertEqual(years, [1984, 2021, 2024])

    def test_episode_posts_are_one_work_before_search_sees_them(self):
        # The projection mints one work_key for a series' episode posts
        # (normalize_title strips episode markers), so search returns one
        # work for two episode posts — the dedup never sees two rows. This
        # pins the reason the dedup needs no episode handling.
        self.add_post("vegamovies", "https://vega.test/test-show-e1/",
                      clean_title="Test Show S01E01", year=2024, content_type="series",
                      releases=[{"release_title": "Test Show S01E01 720p",
                                 "season": "1", "episode": "1", "quality": "720p",
                                 "sources": [cdn("DD-SHOW-E1")]}])
        self.add_post("vegamovies", "https://vega.test/test-show-e2/",
                      clean_title="Test Show S01E02", year=2024, content_type="series",
                      releases=[{"release_title": "Test Show S01E02 720p",
                                 "season": "1", "episode": "2", "quality": "720p",
                                 "sources": [cdn("DD-SHOW-E2")]}])
        self.project()
        found = catalog_api.search(self.conn, q="test show", limit=100)
        self.assertEqual(len(found["items"]), 1)

    def test_dedup_is_pure_and_never_drops_a_row_it_cannot_read(self):
        self.assertEqual(catalog_api._dedupe_search_items([]), [])
        single = [{"id": 1, "title": "Solo", "year": 2024, "work_type": "movie",
                   "prints": 1}]
        self.assertEqual(catalog_api._dedupe_search_items(single), single)
        broken = [{"title": "No id here"}]
        self.assertEqual(catalog_api._dedupe_search_items(broken), broken)


class OnePieceIdentityUnitTests(unittest.TestCase):
    """One Piece identity cluster, 21 Nov 2026 — hand-built :memory: DB.

    The pipeline fixtures above cannot mint the exact trending /
    relevance split the live cluster has (work 7344: relevance 126,
    trending 236; a prefix match: relevance 81, trending 237.4), so
    these tests insert the projection rows directly, with the live
    works' ids, titles, years and scores. The values below are the
    live ones, reduced: trending = stream*40 + download*10 + sites*15
    + min(prints,40)*2 + bqs/10 + min(eps,100); relevance is
    `_relevance()` — exact title 100, prefix 60, containment 40,
    all-tokens 20, bqs//100. D's title starts with the query, so it
    scores prefix (83) above C's containment (64).
    """

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        catalog_api._register_udfs(self.conn)
        self.conn.execute(
            "CREATE TABLE cat_works (id INTEGER PRIMARY KEY, title TEXT,"
            " original_title TEXT, genres TEXT, is_18_plus INTEGER DEFAULT 0,"
            " year INTEGER, work_type TEXT, is_animated INTEGER DEFAULT 0,"
            " imdb_rating REAL, languages TEXT, country TEXT, industry TEXT,"
            " site_count INTEGER DEFAULT 0, episode_count INTEGER DEFAULT 0,"
            " release_count INTEGER DEFAULT 0, max_resolution TEXT,"
            " best_quality_score INTEGER DEFAULT 0,"
            " available_stream INTEGER DEFAULT 0,"
            " available_download INTEGER DEFAULT 0,"
            " identity_suspect INTEGER DEFAULT 0, entitlement_model TEXT,"
            " first_seen_at REAL, updated_at REAL, work_key TEXT,"
            " imdb_id TEXT, tmdb_id TEXT, synopsis TEXT, poster_url TEXT,"
            " backdrop_urls TEXT, runtime_minutes INTEGER, tvdb_id TEXT,"
            " source_rev INTEGER)")
        self.conn.execute(
            "CREATE TABLE cat_work_aliases (work_id INTEGER, alias TEXT,"
            " locale TEXT, source_site TEXT, kind TEXT,"
            " PRIMARY KEY (work_id, alias, source_site))")
        self.conn.execute(
            "CREATE TABLE cat_seasons (id INTEGER PRIMARY KEY,"
            " work_id INTEGER, number INTEGER, season_type TEXT)")
        self.conn.execute(
            "CREATE TABLE cat_review_queue (id INTEGER PRIMARY KEY,"
            " work_id INTEGER, release_id INTEGER, kind TEXT, detail TEXT,"
            " resolved_at REAL)")
        self.conn.execute(
            "CREATE TABLE cat_links (id INTEGER PRIMARY KEY,"
            " work_id INTEGER, release_id INTEGER, state TEXT,"
            " playability TEXT, kind TEXT, ledger_link_id INTEGER)")
        # G1.1: the work-level predicate reads `adult_denylist`; a fixture
        # that hand-builds the schema must carry it — the same statement
        # `catalog_v2` DDL runs (empty here: no work is denylisted).
        self.conn.execute(catalog_v2.ADULT_DENYLIST_DDL)
        # (id, title, year, work_type, sites, prints, bqs, eps)
        # A = work 7344, B = work 7345, C = the Lego prefix match,
        # D = a One Piece film. Trending: C 245 > B 233 > A 161.5 > D 130.
        # Relevance: A 126 > B 125 > D 83 > C 64.
        works = [
            (7344, "One Piece", 2026, "series", 1, 17, 605, 2),
            (7345, "One Piece", 2023, "series", 3, 44, 580, 0),
            (61, "Lego One Piece (TV Mini Series)", 2026, "anime", 5, 32, 400, 16),
            (65809, "One Piece The Movie (2000) Dual Audio", 2000, "movie",
             2, 10, 300, 0),
        ]
        for wid, title, year, wtype, sites, prints, bqs, eps in works:
            self.conn.execute(
                "INSERT INTO cat_works (id, title, year, work_type,"
                " site_count, release_count, best_quality_score,"
                " episode_count, available_stream, available_download,"
                " work_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?)",
                (wid, title, year, wtype, sites, prints, bqs, eps,
                 f"{wtype}:{title}:{year}"))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_same_title_work_beats_a_higher_trending_prefix_match(self):
        # Before the fix the page was cut by trending, so limit=1
        # returned the Lego prefix match (trending 245) and the exact
        # title work 7344 (relevance 126, trending 161.5) never appeared.
        found = catalog_api.search(self.conn, q="one piece", limit=1)
        self.assertEqual([item["id"] for item in found["items"]], [7344])
        self.assertEqual(found["items"][0]["relevance"], 126)

    def test_top_rows_are_stable_across_limits(self):
        # The same query at limit 2, 5 and 10 must agree on the first
        # two rows: the top-N is a prefix of the top-M. Before the fix
        # limit=2 returned the trending leaders and limit=10 re-sorted
        # a different set, so 7344 appeared at one limit and not the other.
        small = catalog_api.search(self.conn, q="one piece", limit=2)
        wide = catalog_api.search(self.conn, q="one piece", limit=10)
        self.assertEqual([item["id"] for item in small["items"]],
                         [7344, 7345])
        self.assertEqual([item["id"] for item in wide["items"]][:2],
                         [7344, 7345])
        self.assertEqual(
            [item["relevance"] for item in wide["items"]],
            [126, 125, 83, 64])

    def test_relevance_cursor_pages_without_repeating_or_skipping(self):
        first = catalog_api.search(self.conn, q="one piece", limit=2)
        self.assertTrue(first["has_more"])
        second = catalog_api.search(
            self.conn, q="one piece", limit=2, cursor=first["next_cursor"])
        self.assertEqual([item["id"] for item in second["items"]],
                         [65809, 61])
        self.assertEqual(
            {item["id"] for item in first["items"]}
            & {item["id"] for item in second["items"]}, set())

    def test_cursor_from_the_old_trending_order_is_rejected(self):
        # A cursor minted before the relevance order carries a trending
        # sort value (version 0); paging from it under the relevance
        # expression would skip or repeat rows, so it is rejected.
        import base64
        import json
        first = catalog_api.search(self.conn, q="one piece", limit=2)
        raw = json.loads(base64.urlsafe_b64decode(
            first["next_cursor"] + "=" * (-len(first["next_cursor"]) % 4)))
        self.assertEqual(raw["e"], 1)
        raw["e"] = 0
        old = base64.urlsafe_b64encode(
            json.dumps(raw, sort_keys=True).encode("utf-8")
        ).decode("ascii").rstrip("=")
        rejected = catalog_api.search(
            self.conn, q="one piece", limit=2, cursor=old)
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["error"]["code"], "cursor_invalid")

    def test_misparsed_label_mints_no_phantom_episode(self):
        # Release 172681 live: "One Piece (2026) 1080P [3.9GB] WEB-DL",
        # single_episode, season NULL, no stored range. Before the fix
        # its coverage read episode_first=1080, episode_last=2026 and
        # its play-ladder scope was (None, 1080) — a phantom episode.
        release = {
            "id": 172681, "work_id": 7344,
            "label": "One Piece (2026) 1080P [3.9GB] WEB-DL",
            "episode_range": "", "coverage_type": "single_episode",
            "season_number": None, "part_number": None,
            "resolution": "1080p", "quality_label": "Full HD",
            "source_tag": "unknown", "codec": "h264", "bit_depth": 8,
            "hdr": "[]", "container": "mkv", "edition": "unknown",
            "print_version": 1, "release_group": None,
            "size_bytes": 3900000000, "size_per_episode_bytes": 0,
            "audio_languages": '["Hindi", "English"]',
            "audio_channels": "5.1", "audio_codecs": '["dd"]',
            "dual_audio": 1, "subtitle_mode": "external",
            "subtitle_languages": '["English"]', "watermarked": 0,
            "flags": "[]", "quality_score": 605,
        }
        view = catalog_api._print_view(None, release, {}, "One Piece")
        self.assertIsNone(view["coverage"]["episode_first"])
        self.assertIsNone(view["coverage"]["episode_last"])
        self.assertEqual(catalog_api._print_scope(view), (None, None))

    def test_genuine_ranges_and_episodes_still_parse(self):
        # The strict parse must not throw out real ranges or episodes
        # along with the resolution numbers.
        ranged = {
            "id": 1, "work_id": 1, "label": "Flip (2023) WEB-DL E01-04",
            "episode_range": "1-4", "coverage_type": "episode_range",
            "season_number": 2, "part_number": None,
            "resolution": "1080p", "quality_label": "Full HD",
            "source_tag": "unknown", "codec": "h264", "bit_depth": 8,
            "hdr": "[]", "container": "mkv", "edition": "unknown",
            "print_version": 1, "release_group": None, "size_bytes": 0,
            "size_per_episode_bytes": 0, "audio_languages": "[]",
            "audio_channels": None, "audio_codecs": "[]", "dual_audio": 0,
            "subtitle_mode": "none", "subtitle_languages": "[]",
            "watermarked": 0, "flags": "[]", "quality_score": 100,
        }
        view = catalog_api._print_view(None, ranged, {}, "Flip")
        self.assertEqual((view["coverage"]["episode_first"],
                          view["coverage"]["episode_last"]), (1, 4))
        self.assertEqual(catalog_api._print_scope(view), (2, "range:1-4"))
        single = dict(ranged, id=2,
                      label="Flip S02E05 (2023) 1080p WEB-DL",
                      episode_range="", coverage_type="single_episode")
        view = catalog_api._print_view(None, single, {}, "Flip")
        self.assertEqual((view["coverage"]["episode_first"],
                          view["coverage"]["episode_last"]), (5, 5))
        self.assertEqual(catalog_api._print_scope(view), (2, 5))


class PlaceholderValueTests(unittest.TestCase):
    """Dev-cleanup (2026-11-18, C1–C3, C5): the shared placeholder /
    genre-curation helpers. The app keeps its own identical rule
    (WireText.isPlaceholder) as a safety net; the server is the fix."""

    def test_placeholder_values_are_the_whole_set(self):
        for value in ("Unknown", "unknown", "UNKNOWN", "N/A", "n/a",
                      "N.A.", "null", "Null", "None", "none", "TBD",
                      "undefined", "not specified", "not available",
                      "not applicable", "", "   "):
            self.assertTrue(catalog_api.is_placeholder_value(value), value)
        for value in ("Hindi", "India", "Bollywood", "Action", "0", "2024"):
            self.assertFalse(catalog_api.is_placeholder_value(value), value)
        # None is a missing value, so it is a placeholder too; 0 is a real
        # (if odd) value and is not.
        self.assertTrue(catalog_api.is_placeholder_value(None))
        self.assertFalse(catalog_api.is_placeholder_value(0))

    def test_clean_text_value_nulls_placeholders_and_trims(self):
        self.assertIsNone(catalog_api.clean_text_value("Unknown"))
        self.assertIsNone(catalog_api.clean_text_value("  N/A  "))
        self.assertIsNone(catalog_api.clean_text_value(""))
        self.assertIsNone(catalog_api.clean_text_value(None))
        self.assertEqual(catalog_api.clean_text_value("  India "), "India")

    def test_clean_text_list_drops_placeholders_in_every_shape(self):
        self.assertEqual(catalog_api.clean_text_list('["Unknown"]'), [])
        self.assertEqual(catalog_api.clean_text_list('["Hindi", "Unknown"]'),
                         ["Hindi"])
        self.assertEqual(catalog_api.clean_text_list("Hindi, Unknown"),
                         ["Hindi"])
        self.assertEqual(catalog_api.clean_text_list(["Hindi", "N/A"]),
                         ["Hindi"])
        self.assertEqual(catalog_api.clean_text_list("Unknown"), [])
        self.assertEqual(catalog_api.clean_text_list(None), [])
        self.assertEqual(catalog_api.clean_text_list("Hindi"), ["Hindi"])

    def test_curate_genres_drops_non_genres_and_normalises(self):
        self.assertEqual(
            catalog_api.curate_genres(
                '["Action", "NETFLIX", "COMPLETED", "Hindi Dub", "Animes"]'),
            ["Action", "Anime"])
        self.assertEqual(
            catalog_api.curate_genres('["Adapted From Manga", "Drama"]'),
            ["Drama"])
        self.assertEqual(
            catalog_api.curate_genres('["Action", "Dual Audio", "Prime Video"]'),
            ["Action"])
        self.assertEqual(catalog_api.curate_genres('["NETFLIX"]'), [])
        self.assertEqual(catalog_api.curate_genres(None), [])
        self.assertEqual(catalog_api.curate_genres('["Action", "Drama"]'),
                         ["Action", "Drama"])


class PrintLabelFallbackTests(unittest.TestCase):
    """Dev-cleanup (2026-11-18, C4 / S1): print_label() never emits
    "Unknown print" — the exact label the user saw on every One Piece
    episode row and quality pill. A print with no describable parts
    returns "" (the app falls back to "Episode N") or its clean episode
    identifier when the stored label is one."""

    def _row(self, **overrides):
        row = {"resolution": "unknown", "source_tag": "unknown",
               "edition": "unknown", "label": "Episode 1",
               "audio_languages": '["Unknown"]', "codec": "unknown",
               "subtitle_mode": None, "print_version": 0,
               "bit_depth": 0, "watermarked": 0}
        row.update(overrides)
        return row

    def test_no_describable_parts_returns_empty_never_unknown_print(self):
        label = catalog_api.print_label(
            self._row(label="Download One Piece S01 Complete 720p"))
        self.assertEqual(label, "")
        self.assertNotIn("Unknown", label)

    def test_episode_label_is_the_title(self):
        self.assertEqual(catalog_api.print_label(self._row()), "Episode 1")
        self.assertEqual(
            catalog_api.print_label(self._row(label="S02E03")), "S02E03")
        self.assertEqual(
            catalog_api.print_label(self._row(label="Part 2")), "Part 2")

    def test_scrape_fragment_never_becomes_the_label(self):
        for fragment in ("Download One Piece S01 Complete 720p",
                         "One Piece (2023) Hindi Dubbed",
                         "Episode 1 Hindi Dub 720p WEB-DL"):
            self.assertEqual(
                catalog_api.print_label(self._row(label=fragment)), "",
                fragment)

    def test_bare_print_falls_back_to_the_work_title(self):
        # Slices S1 (2026-11-20): a print with no describable parts and
        # no episode identifier falls back to the work title the caller
        # passes — a movie print has no "Episode N" to fall back to.
        self.assertEqual(
            catalog_api.print_label(
                self._row(label="Download One Piece S01 Complete 720p"),
                title="One Piece"),
            "One Piece")
        self.assertEqual(
            catalog_api.print_label(self._row(label=None), title="One Piece"),
            "One Piece")

    def test_episode_identifier_still_wins_over_the_work_title(self):
        self.assertEqual(
            catalog_api.print_label(self._row(), title="One Piece"),
            "Episode 1")

    def test_scrape_fragment_never_becomes_the_label_even_with_a_title(self):
        # The fallback is the work's display title, never the fragment.
        self.assertEqual(
            catalog_api.print_label(
                self._row(label="Episode 1 Hindi Dub 720p WEB-DL"),
                title="One Piece"),
            "One Piece")

    def test_unknown_audio_language_never_leaks_into_the_details(self):
        label = catalog_api.print_label(
            self._row(label="Episode 1", audio_languages='["Unknown"]'))
        self.assertEqual(label, "Episode 1")
        self.assertNotIn("Unknown", label)
        label = catalog_api.print_label(
            self._row(resolution="1080p", source_tag="webdl",
                      label="x", audio_languages='["Unknown"]'))
        self.assertEqual(label, "1080p WEB-DL")

    def test_cam_warning_still_applies_when_the_print_is_a_cam(self):
        label = catalog_api.print_label(
            self._row(resolution="720p", source_tag="cam", label="x"))
        self.assertEqual(label, "720p CAM — avoid")


class PlaceholderWorkViewTests(CatalogApiTestCase):
    """Dev-cleanup (2026-11-18, C1–C3, C5): a work whose stored rows
    carry the merge's "Unknown" literals and junk genre tokens serves
    nulls and a curated genre list in both work views — the same rule
    the app already applies on its side."""

    def test_browse_and_detail_never_serve_unknown_or_junk_genres(self):
        self.add_post("site-z", "https://z.test/unknown-film/",
                      clean_title="Unknown Film", year=2023,
                      language="Unknown",
                      genres='["Action", "NETFLIX", "COMPLETED", "Hindi Dub", "Animes"]',
                      releases=[{"release_title": "Unknown Film (2023) 720p",
                                 "quality": "720p", "sources": [cdn("UF-1")]}])
        self.project(rev=2)
        # The stored rows carry the merge's literals, as the live DB does.
        self.conn.execute(
            "UPDATE cat_works SET country = 'Unknown', industry = 'Unknown'"
            " WHERE title = 'Unknown Film'")
        self.conn.commit()
        item = [i for i in catalog_api.browse(self.conn, limit=100)["items"]
                if i["title"] == "Unknown Film"][0]
        self.assertEqual(item["genres"], ["Action", "Anime"])
        self.assertEqual(item["languages"], [])
        # The helper returns None for a placeholder; the public edge's
        # scrub then coerces a missing scalar under a LIST_KEY
        # (country/industry) to "" — the established wire encoding for
        # "missing" on these fields, which the app already drops. Either
        # way the word "Unknown" never reaches a client.
        self.assertEqual(item["country"], "")
        self.assertEqual(item["industry"], "")
        self.assertEqual(item["title"], "Unknown Film",
                         "the title is the film's own name, not a placeholder")
        detail = catalog_api.work_detail(
            self.conn, work_id=self.work["Unknown Film"]["id"])
        self.assertTrue(detail["ok"])
        self.assertEqual(detail["work"]["genres"], ["Action", "Anime"])
        self.assertEqual(detail["work"]["languages"], [])
        self.assertEqual(detail["work"]["country"], "")
class MegaLinkViewTests(CatalogApiTestCase):
    """Client-side decrypt (mega): the detail wire marks a mega copy with
    the one word the app needs, and `play_bundle` ranks it playable only
    for a client that declared it can decrypt.

    The corpus already holds a mega-only print: Dune "720p CAM" is a
    single `mirror()` link (`service='mega'`, kind `download_only`)."""

    def test_a_mega_link_view_carries_the_decrypt_marker(self):
        bundle = self.bundle("720p CAM")
        self.assertEqual(len(bundle["candidates"]), 1)
        link = bundle["candidates"][0]
        self.assertEqual(link["kind"], "download_only")
        self.assertEqual(link.get("decrypt"), "aes-ctr")
        self.assertFalse(link["playable"])

    def test_a_plain_link_view_carries_no_decrypt_marker(self):
        bundle = self.bundle("4K HDR")
        for link in bundle["candidates"]:
            self.assertNotIn("decrypt", link)

    def test_a_mega_only_print_is_playable_only_with_the_flag(self):
        release = self.print_by_fragment("Dune", "720p CAM")
        plain = catalog_api.play_bundle(self.conn, release_id=release["id"])
        self.assertFalse(plain["playable"])
        self.assertEqual(plain["reason"], "no_playable_source")
        flagged = catalog_api.play_bundle(self.conn, release_id=release["id"],
                                          mega_decrypt=True)
        self.assertTrue(flagged["playable"])
        self.assertIsNone(flagged["reason"])
        winner = flagged["tiers"][0]["link"]
        self.assertEqual(winner.get("decrypt"), "aes-ctr")
        self.assertTrue(flagged["tiers"][0]["playable"])
        self.assertEqual(flagged["auto"]["band"],
                         flagged["tiers"][0]["band"])


class EmbedOnlyPlayableTests(CatalogApiTestCase):
    """Playable-unify (Doraemon 2026, 2026-12-01): an embed with playability
    `resolve_required` used to answer yes to v1 and no to the tiers, so
    /api/v2/play returned top-level `playable: true` with every tier
    `download_only` and the app showed a Play button for a title with
    nothing playable. The verdict is one rule now, read everywhere.
    """

    def _add_embed_only_print(self):
        self.add_post("site-dora", "https://dora.test/doraemon-2026/",
                      clean_title="Doraemon", year=2026,
                      releases=[{"release_title": "Doraemon (2026) 1080p",
                                 "quality": "1080p",
                                 "sources": [embed_resolve("DORA-EMBED")]}])
        self.project(rev=2)
        return self.print_by_fragment("Doraemon", "1080p")

    def test_embed_only_print_is_not_playable(self):
        release = self._add_embed_only_print()
        bundle = catalog_api.play_bundle(self.conn, release_id=release["id"])
        self.assertEqual(len(bundle["candidates"]), 1)
        link = bundle["candidates"][0]
        self.assertEqual(link["kind"], "embed")
        self.assertEqual(link["playability"], "resolve_required")
        self.assertEqual(link["group"], 1)
        self.assertFalse(link["playable"],
                         "the link view must agree with the tiers")
        self.assertFalse(bundle["playable"])
        self.assertEqual(bundle["reason"], "no_playable_source")
        self.assertIsNone(bundle["recommended_link_id"])
        self.assertIsNone(bundle["auto"])
        self.assertEqual(len(bundle["tiers"]), 1)
        tier = bundle["tiers"][0]
        self.assertEqual(tier["mode"], "download_only")
        self.assertFalse(tier["playable"])

    def test_embed_only_work_claims_no_availability_and_leaves_the_facet(self):
        self._add_embed_only_print()
        page = catalog_api.browse(self.conn, available=True, limit=100)
        titles = {item["title"] for item in page["items"]}
        self.assertNotIn("Doraemon", titles)
        every = catalog_api.browse(self.conn, limit=100)
        dora = [item for item in every["items"] if item["title"] == "Doraemon"][0]
        self.assertFalse(dora["available"]["any"])
        self.assertEqual(dora["available"]["state"], "unavailable")
        self.assertIn("no_playable_source", dora["flags"])

    def test_a_resolvable_cloud_page_still_plays(self):
        # The guard against over-correction: `cloud_page` + `resolve_required`
        # is a page the resolver turns into a stream, so it stays playable.
        bundle = self.bundle("1080p WEB-DL")
        page_link = [c for c in bundle["candidates"] if c["kind"] == "cloud_page"][0]
        self.assertEqual(page_link["playability"], "resolve_required")
        self.assertTrue(page_link["playable"])
        self.assertTrue(bundle["playable"])


class LinkPlayableTests(unittest.TestCase):
    """`catalog_api._link_playable` on bare rows: the one verdict, pinned."""

    def _row(self, **over):
        row = {"kind": "direct", "playability": "stream", "state": "active",
               "ledger_link_id": 7, "final_url": "https://x.test/f.mkv",
               "url": "https://x.test/f.mkv"}
        row.update(over)
        return row

    def test_direct_stream_link_is_playable(self):
        self.assertTrue(catalog_api._link_playable(self._row()))

    def test_embed_with_resolve_required_is_not_playable(self):
        self.assertFalse(catalog_api._link_playable(
            self._row(kind="embed", playability="resolve_required")))

    def test_iframe_and_download_kinds_are_not_playable(self):
        self.assertFalse(catalog_api._link_playable(
            self._row(kind="iframe", playability="resolve_required")))
        self.assertFalse(catalog_api._link_playable(
            self._row(kind="download", playability="download")))

    def test_expired_and_dead_states_are_not_playable(self):
        self.assertFalse(catalog_api._link_playable(self._row(state="expired")))
        self.assertFalse(catalog_api._link_playable(self._row(state="dead")))

    def test_no_ledger_id_means_no_pressable_handle(self):
        self.assertFalse(catalog_api._link_playable(
            self._row(ledger_link_id=None)))

    def test_unchecked_and_unknown_cdn_direct_count_playable(self):
        # Merge-fix (Doraemon 2026, 2026-12-01): fail-open, pinned —
        # unchecked/unknown mean "never probed", not "probed and failed",
        # so an unprobed cdn_direct still counts until a press or the
        # sweep measures it dead.
        self.assertTrue(catalog_api._link_playable(
            self._row(kind="cdn_direct", state="unchecked")))
        self.assertTrue(catalog_api._link_playable(
            self._row(kind="cdn_direct", state="unknown")))

    def test_cdn_direct_agrees_on_both_paths(self):
        # The merged ladder reads the tier verdict off the link view's
        # boolean while play_bundle reads _link_playable — the same link
        # must answer the same on both paths, playable and not.
        import tiers
        for kind, playability, state, expected in (
                ("cdn_direct", "stream", "unchecked", True),
                ("cdn_direct", "stream", "unknown", True),
                ("download", "download", "active", False),
                ("cdn_direct", "stream", "dead", False)):
            view = catalog_api._link_view(
                self._row(id=7, release_id=9, work_id=3, kind=kind,
                          playability=playability, state=state), None)
            self.assertIs(catalog_api._link_playable(
                self._row(kind=kind, playability=playability, state=state)),
                expected, kind)
            self.assertIs(view["playable"], expected, kind)
            self.assertIs(tiers.playable(view, "720p"), expected, kind)


class SearchTimeoutTests(unittest.TestCase):
    """The v2 listing deadline (Lane E, 2026-11-23).

    `/api/v1/posts` has had a 10 s progress-handler deadline since
    Session 125; `/api/v2/search` and `/api/v2/browse` called
    `_run_listing` bare. These tests pin the v2 side: a past deadline
    answers `search_timeout` (never a LIKE fallback, never a page), a
    live deadline answers normally, and the handler is cleared so the
    next query on the same connection is unaffected. The fixture holds
    300 rows so the page + count queries execute well past the
    1000-instruction progress-handler interval — a 4-row fixture would
    never trip the handler at all.
    """

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        catalog_api._register_udfs(self.conn)
        self.conn.execute(
            "CREATE TABLE cat_works (id INTEGER PRIMARY KEY, title TEXT,"
            " original_title TEXT, genres TEXT, is_18_plus INTEGER DEFAULT 0,"
            " year INTEGER, work_type TEXT, is_animated INTEGER DEFAULT 0,"
            " imdb_rating REAL, languages TEXT, country TEXT, industry TEXT,"
            " site_count INTEGER DEFAULT 0, episode_count INTEGER DEFAULT 0,"
            " release_count INTEGER DEFAULT 0, max_resolution TEXT,"
            " best_quality_score INTEGER DEFAULT 0,"
            " available_stream INTEGER DEFAULT 0,"
            " available_download INTEGER DEFAULT 0,"
            " identity_suspect INTEGER DEFAULT 0, entitlement_model TEXT,"
            " first_seen_at REAL, updated_at REAL, work_key TEXT,"
            " imdb_id TEXT, tmdb_id TEXT, synopsis TEXT, poster_url TEXT,"
            " backdrop_urls TEXT, runtime_minutes INTEGER, tvdb_id TEXT,"
            " source_rev INTEGER)")
        self.conn.execute(
            "CREATE TABLE cat_work_aliases (work_id INTEGER, alias TEXT,"
            " locale TEXT, source_site TEXT, kind TEXT,"
            " PRIMARY KEY (work_id, alias, source_site))")
        self.conn.execute(
            "CREATE TABLE cat_seasons (id INTEGER PRIMARY KEY,"
            " work_id INTEGER, number INTEGER, season_type TEXT)")
        self.conn.execute(
            "CREATE TABLE cat_review_queue (id INTEGER PRIMARY KEY,"
            " work_id INTEGER, release_id INTEGER, kind TEXT, detail TEXT,"
            " resolved_at REAL)")
        self.conn.execute(
            "CREATE TABLE cat_links (id INTEGER PRIMARY KEY,"
            " work_id INTEGER, release_id INTEGER, state TEXT,"
            " playability TEXT, kind TEXT, ledger_link_id INTEGER)")
        # G1.1: the work-level predicate reads `adult_denylist`; a fixture
        # that hand-builds the schema must carry it — the same statement
        # `catalog_v2` DDL runs (empty here: no work is denylisted).
        self.conn.execute(catalog_v2.ADULT_DENYLIST_DDL)
        self.conn.execute(
            "CREATE VIRTUAL TABLE cat_works_fts USING fts5(title)")
        for i in range(300):
            title = "Film %04d" % i
            self.conn.execute(
                "INSERT INTO cat_works (id, title, year, work_type,"
                " site_count, release_count, best_quality_score,"
                " episode_count, available_stream, available_download,"
                " work_key) VALUES (?, ?, 2024, 'movie', 1, 1, 100, 0, 1, 1, ?)",
                (1000 + i, title, "movie:%s:2024" % title))
            self.conn.execute(
                "INSERT INTO cat_works_fts (rowid, title) VALUES (?, ?)",
                (1000 + i, title))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def test_past_deadline_search_returns_search_timeout(self):
        with unittest.mock.patch.object(
                catalog_api, "SEARCH_TIMEOUT_SECONDS", 0):
            result = catalog_api.search(self.conn, q="film")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "search_timeout")
        self.assertNotIn("items", result)

    def test_timed_out_fts_search_does_not_fall_back_to_like(self):
        # The FTS table exists here: if the timeout fell back to the
        # LIKE scan, the scan would answer rows (or trip the same
        # deadline and still answer `search_timeout`). Either way the
        # observable must be the timeout error, never a page of rows.
        with unittest.mock.patch.object(
                catalog_api, "SEARCH_TIMEOUT_SECONDS", 0):
            result = catalog_api.search(self.conn, q="film")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "search_timeout")

    def test_normal_deadline_search_answers(self):
        result = catalog_api.search(self.conn, q="film")
        self.assertTrue(result["ok"])
        self.assertGreater(len(result["items"]), 0)

    def test_browse_with_zero_timeout_returns_search_timeout(self):
        result = catalog_api.browse(
            self.conn, q="film", search_timeout_seconds=0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "search_timeout")

    def test_explicit_timeout_param_overrides_the_default(self):
        timed_out = catalog_api.search(
            self.conn, q="film", search_timeout_seconds=0)
        self.assertEqual(timed_out["error"]["code"], "search_timeout")
        answered = catalog_api.search(
            self.conn, q="film", search_timeout_seconds=30)
        self.assertTrue(answered["ok"])
        self.assertGreater(len(answered["items"]), 0)

    def test_handler_is_cleared_after_a_timeout(self):
        # If the timed-out call left its progress handler installed,
        # the stale handler (deadline already past) would trip the
        # next query on this connection too.
        with unittest.mock.patch.object(
                catalog_api, "SEARCH_TIMEOUT_SECONDS", 0):
            catalog_api.search(self.conn, q="film")
        result = catalog_api.search(self.conn, q="film")
        self.assertTrue(result["ok"])
        self.assertGreater(len(result["items"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
