#!/usr/bin/env python3
"""Real scenario tests for the catalog v2 projector.

Every case feeds the ingest ledger through `fast_fetch.save_scraped_data` (the same
path a scraper uses), rebuilds the canonical layer with `catalog_v2.project`, and then
asserts on the rows the API would serve. Nothing is mocked: if the projector drops a
print, merges two different works or invents an episode, one of these tests fails.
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

import adult_denylist
import backfill_dub_status
import catalog_api
import catalog_v2
import dedup_fold
import fast_fetch
import link_health
import poster_guard
import redact
import release_descriptor
import repair_penguin_episodes as fix
import validate_catalog_full
import viewer


def _row(conn, sql, *args):
    conn.row_factory = sqlite3.Row
    return conn.execute(sql, args).fetchone()


class ProjectionTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "catalog.db"
        # save_scraped_data resolves its own connection from fast_fetch.DB_PATH, so an
        # unpatched path here would write fixtures into the developer's real catalog.
        self._patches = [
            unittest.mock.patch.object(fast_fetch, "DB_PATH", self.db_path),
            unittest.mock.patch.object(viewer, "DB_PATH", self.db_path),
        ]
        for patcher in self._patches:
            patcher.start()
        fast_fetch.init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.summary = None

    def tearDown(self):
        self.conn.close()
        for patcher in self._patches:
            patcher.stop()
        self.tmp.cleanup()

    # ---- ledger builders -------------------------------------------------- #
    def add_post(self, site, url, *, title=None, clean_title="Example Film", year=2024,
                 content_type="movie", imdb_id=None, tmdb_id=None, is_18_plus=0,
                 is_animated=0, poster_url="https://cdn/poster.jpg",
                 canonical_key=None, releases=()):
        data = {
            "url": url,
            "slug": url.rstrip("/").split("/")[-1],
            "title": title or f"{clean_title} ({year})",
            "clean_title": clean_title,
            "year": year,
            "content_type": content_type,
            "seasons": None,
            "poster_url": poster_url,
            "backdrop_urls": None,
            "imdb_rating": 7.5,
            "genres": '["Action"]',
            "synopsis": f"{clean_title} synopsis",
            "is_18_plus": is_18_plus,
            "is_animated": is_animated,
            "source_site": site,
            "industry": "Bollywood",
            "country": "India",
            "language": "Hindi",
            "canonical_key": canonical_key or fast_fetch.generate_canonical_key(clean_title, year),
            "tmdb_id": tmdb_id,
            "imdb_id": imdb_id,
            "releases": [dict(r) for r in releases],
        }
        data["releases"] = [self._release(data, r) for r in releases]
        post_id = fast_fetch.save_scraped_data(data, enrich_metadata=False, ensure_db=False)
        # The ingester always writes 'active'; the health checker is what marks a link
        # dead, so the fixture reproduces that second step the same way production does.
        for rel in data["releases"]:
            for src in rel.get("sources") or []:
                if src.get("status") and src["status"] != "active":
                    self.conn.execute(
                        "UPDATE download_sources SET status = ? WHERE source_url = ?",
                        (src["status"], src["source_url"]))
        self.conn.commit()
        return post_id

    @staticmethod
    def _release(post, spec):
        rel = {
            "release_title": spec.get("release_title", f"{post['clean_title']} 1080p"),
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
        return rel

    def project(self, reset=True):
        self.conn.commit()
        self.summary = catalog_v2.project(self.conn, rev=1, verbose=False, reset=reset)
        return self.summary

    # ---- assertions helpers ----------------------------------------------- #
    def works(self, title, year=None):
        if year is None:
            return self.conn.execute(
                "SELECT * FROM cat_works WHERE title = ?", (title,)).fetchall()
        return self.conn.execute(
            "SELECT * FROM cat_works WHERE title = ? AND year = ?", (title, year)).fetchall()

    def releases(self, work_id):
        return self.conn.execute(
            "SELECT * FROM cat_releases WHERE work_id = ? ORDER BY quality_score DESC, id",
            (work_id,)).fetchall()

    def links(self, release_id):
        return self.conn.execute(
            "SELECT * FROM cat_links WHERE release_id = ?", (release_id,)).fetchall()


class WorkIdentityTests(ProjectionTestCase):
    """One real work must be exactly one catalog row, whatever sites claim."""

    def add_two_source_release(self, site, url, **kw):
        return self.add_post(site, url, releases=[
            {"release_title": f"{kw.get('clean_title', 'Example Film')} 1080p WEB-DL",
             "quality": "1080p", "sources": [self.cdn_link(f"{site}-a")]},
            {"release_title": f"{kw.get('clean_title', 'Example Film')} 480p",
             "quality": "480p", "sources": [self.cdn_link(f"{site}-b")]},
        ], **kw)

    @staticmethod
    def cdn_link(tag):
        return {"source_name": "CDN", "service": "google_cdn", "resource_id": tag,
                "source_url": f"https://video-downloads.googleusercontent.com/{tag}",
                "final_url": f"https://video-downloads.googleusercontent.com/{tag}",
                "playback_type": "direct", "is_temporary": 0, "status": "active"}

    def test_same_title_year_from_two_sites_is_one_work(self):
        self.add_two_source_release("hdhub4u", "https://hdhub4u.test/example-film/",
                                    clean_title="Example Film", year=2024)
        self.add_two_source_release("ssrmovies", "https://ssrmovies.test/example-film-2024/",
                                    clean_title="Example Film", year=2024)
        summary = self.project()
        works = self.works("Example Film", 2024)
        self.assertEqual(len(works), 1, "two sites produced sibling works")
        work = works[0]
        self.assertEqual(work["site_count"], 2)
        self.assertEqual(work["release_count"], 4)
        pages = self.conn.execute(
            "SELECT page_url FROM cat_work_sites WHERE work_id = ? ORDER BY page_url",
            (work["id"],)).fetchall()
        self.assertEqual(len(pages), 2)
        # every link from both sites survived
        links = self.conn.execute(
            "SELECT COUNT(*) FROM cat_links WHERE work_id = ?", (work["id"],)).fetchone()[0]
        self.assertEqual(links, 4)
        self.assertEqual(summary["links"], 4)

    def test_imdb_id_merges_even_when_titles_differ(self):
        self.add_post("vegamovies", "https://vega.test/movie/baby-2020/",
                      clean_title="Baby", year=2020, imdb_id="tt13044378",
                      releases=[{"release_title": "Baby (2020) Hindi 720p", "quality": "720p"}])
        self.add_post("multimovies", "https://mm.test/movie/baby/",
                      clean_title="Baby", year=2020, imdb_id="tt13044378",
                      releases=[{"release_title": "Baby (2020) 1080p", "quality": "1080p"}])
        self.project()
        works = self.conn.execute(
            "SELECT * FROM cat_works WHERE imdb_id = 'tt13044378'").fetchall()
        self.assertEqual(len(works), 1)
        self.assertEqual(works[0]["release_count"], 2)

    def test_movie_and_series_never_collapse_together(self):
        self.add_post("site-a", "https://a.test/nova-2019/",
                      clean_title="Nova", year=2019, content_type="movie")
        self.add_post("site-b", "https://b.test/nova-series/",
                      clean_title="Nova", year=2019, content_type="series",
                      releases=[{"release_title": "Nova S01E01", "season": "1", "episode": "1"}])
        self.project()
        works = self.works("Nova", 2019)
        self.assertEqual(len(works), 2)
        self.assertEqual({w["work_type"] for w in works}, {"movie", "series"})

    def test_sequel_with_same_slug_but_different_year_stays_separate(self):
        self.add_post("site-a", "https://a.test/alone-2015/", clean_title="Alone", year=2015)
        self.add_post("site-a", "https://a.test/alone-4-2024/", clean_title="Alone 4", year=2024)
        self.project()
        self.assertEqual(len(self.works("Alone", 2015)), 1)
        self.assertEqual(len(self.works("Alone 4", 2024)), 1)

    def test_part_number_is_not_folded_into_the_parent_title(self):
        self.add_post("site-a", "https://a.test/krrish-3/",
                      clean_title="Krrish Part 3", year=2013)
        self.add_post("site-a", "https://a.test/krrish-4/",
                      clean_title="Krrish Part 4", year=2023)
        self.project()
        keys = [w["work_key"] for w in self.conn.execute(
            "SELECT work_key FROM cat_works ORDER BY year").fetchall()]
        self.assertEqual(len(keys), 2)
        self.assertNotEqual(keys[0], keys[1])

    def test_dirty_season_and_episode_values_do_not_abort_projection(self):
        """Real rows carry 'S01', 'Batch', '150MB/E', '' in the same columns."""
        self.add_post("site-a", "https://a.test/series-one/", clean_title="Series One",
                      year=2022, content_type="series", releases=[
                          {"release_title": "Series One S01 Batch", "season": "S01",
                           "episode": "Batch", "size": "150MB/E", "quality": "unknown"},
                          {"release_title": "Series One E5", "season": "", "episode": "E5",
                           "quality": "720p"},
                      ])
        summary = self.project()
        self.assertEqual(summary["releases"], 2)


class FoldJournalRemapTests(ProjectionTestCase):
    """A fold the gate applied must survive the next projection (T3).

    Without the journal remap, the misfiled post that minted
    ``movie:my penguin friend:2026`` re-mints it on the next rebuild
    and the split returns. The misfiled post is added FIRST here, so
    its year would also win the work row without the native-year pin.
    """

    def add_penguin_posts(self):
        # Misfiled post first (lower id): its year must not win.
        self.add_post("moviesflix",
                      "https://moviesflix.casa/movie/"
                      "my-penguin-friend-2024-hindi-dubbed-web-dl-"
                      "300mb-480p-720p-1080p",
                      title="My Penguin Friend",
                      clean_title="My Penguin Friend", year=2026,
                      releases=[{"release_title": "My Penguin Friend [720p]",
                                 "quality": "720p"}])
        self.add_post("hdtvb", "https://hdtvb.test/my-penguin-friend/",
                      title="My Penguin Friend",
                      clean_title="My Penguin Friend", year=2024,
                      imdb_id="tt8609660", tmdb_id=1159799,
                      releases=[{"release_title":
                                 "My Penguin Friend (2024) 1080p",
                                 "quality": "1080p"}])

    def journal_fold(self, survivor_id, merged_id):
        # Only the keys matter to the projector; the ids are the audit
        # trail (the live fold's real ids where the test DB has them).
        self.conn.executescript(dedup_fold.FOLD_JOURNAL_DDL)
        self.conn.execute(
            "INSERT INTO dedup_fold_journal (survivor_id, merged_id,"
            " survivor_work_key, merged_work_key, title, year, rule,"
            " folded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (survivor_id, merged_id, "imdb:tt8609660",
             "movie:my penguin friend:2026", "My Penguin Friend", 2024,
             dedup_fold.MISFILE_RULE, 1000.0))
        self.conn.commit()

    def test_fold_journal_remap_files_misfiled_post_under_survivor(self):
        self.add_penguin_posts()
        self.project()
        self.assertEqual(len(self.works("My Penguin Friend")), 2)
        survivor = self.conn.execute(
            "SELECT id FROM cat_works"
            " WHERE work_key = 'imdb:tt8609660'").fetchone()
        misfiled = self.conn.execute(
            "SELECT id FROM cat_works"
            " WHERE work_key = 'movie:my penguin friend:2026'").fetchone()
        self.journal_fold(survivor["id"], misfiled["id"])
        # A full rebuild (reset=True) must not re-split the fold.
        self.project(reset=True)
        works = self.works("My Penguin Friend")
        self.assertEqual(len(works), 1)
        work = works[0]
        self.assertEqual(work["work_key"], "imdb:tt8609660")
        self.assertEqual(work["year"], 2024)
        self.assertEqual(work["release_count"], 2)
        self.assertEqual(work["site_count"], 2)

    def test_projection_gap_counts_folded_post_as_folding(self):
        self.add_post("hdtvb", "https://hdtvb.test/my-penguin-friend/",
                      title="My Penguin Friend",
                      clean_title="My Penguin Friend", year=2024,
                      imdb_id="tt8609660", tmdb_id=1159799,
                      releases=[{"release_title":
                                 "My Penguin Friend (2024) 1080p",
                                 "quality": "1080p"}])
        self.project()
        survivor = self.conn.execute(
            "SELECT id FROM cat_works"
            " WHERE work_key = 'imdb:tt8609660'").fetchone()
        # One more misfiled post arrives after the watermark.
        self.add_post("moviesflix",
                      "https://moviesflix.casa/movie/"
                      "my-penguin-friend-2024-hindi-dubbed-web-dl-"
                      "300mb-480p-720p-1080p",
                      title="My Penguin Friend",
                      clean_title="My Penguin Friend", year=2026,
                      releases=[{"release_title": "My Penguin Friend [480p]",
                                 "quality": "480p"}])
        gap = catalog_v2.projection_gap(self.conn)
        self.assertEqual(gap["posts_since_projection"], 1)
        self.assertEqual(gap["new_works"], 1)
        self.assertEqual(gap["folding_posts"], 0)
        self.journal_fold(survivor["id"], 193102)
        gap = catalog_v2.projection_gap(self.conn)
        self.assertEqual(gap["posts_since_projection"], 1)
        self.assertEqual(gap["new_works"], 0)
        self.assertEqual(gap["folding_posts"], 1)

    def test_remap_does_not_touch_id_carrying_remake(self):
        self.add_penguin_posts()
        self.project()
        survivor = self.conn.execute(
            "SELECT id FROM cat_works"
            " WHERE work_key = 'imdb:tt8609660'").fetchone()
        misfiled = self.conn.execute(
            "SELECT id FROM cat_works"
            " WHERE work_key = 'movie:my penguin friend:2026'").fetchone()
        self.journal_fold(survivor["id"], misfiled["id"])
        # A genuine later film with its own imdb id still mints its
        # own work: work_key_for prefers the id, so the remap never
        # sees it.
        self.add_post("vegamovies",
                      "https://vegamovies.test/my-penguin-friend-2026/",
                      title="My Penguin Friend",
                      clean_title="My Penguin Friend", year=2026,
                      imdb_id="tt9999999",
                      releases=[{"release_title":
                                 "My Penguin Friend (2026) 1080p",
                                 "quality": "1080p"}])
        self.project(reset=True)
        keys = sorted(w["work_key"]
                      for w in self.works("My Penguin Friend"))
        self.assertEqual(keys, ["imdb:tt8609660", "imdb:tt9999999"])


class PrintRankingTests(ProjectionTestCase):
    """Prints are ordered by measured quality, never by insertion order."""

    def add_prints(self):
        self.add_post("site-a", "https://a.test/dune-2/", clean_title="Dune", year=2024,
                      releases=[
                          {"release_title": "Dune (2024) 4K HDR 10bit BluRay ESub",
                           "quality": "2160p", "codec": "x265", "size": "12GB"},
                          {"release_title": "Dune (2024) 1080p WEB-DL",
                           "quality": "1080p", "codec": "x264", "size": "3GB"},
                          {"release_title": "Dune (2024) 720p CAM Watermarked",
                           "quality": "720p", "codec": "x264", "size": "1GB"},
                          {"release_title": "Dune (2024) 480p",
                           "quality": "480p", "codec": "x264", "size": "400MB"},
                      ])
        self.project()
        return self.releases(self.works("Dune", 2024)[0]["id"])

    def test_better_print_scores_higher(self):
        rels = self.add_prints()
        scores = [r["quality_score"] for r in rels]
        self.assertEqual(scores, sorted(scores, reverse=True))
        by_label = {r["resolution"]: r for r in rels}
        self.assertGreater(by_label["2160p"]["quality_score"], by_label["480p"]["quality_score"])

    def test_cam_never_outranks_a_clean_web_dl(self):
        rels = self.add_prints()
        cam = next(r for r in rels if r["source_tag"] == "cam")
        web = next(r for r in rels if r["source_tag"] == "web_dl")
        self.assertLess(cam["quality_score"], web["quality_score"])
        self.assertEqual(cam["official_print"], 0)
        self.assertEqual(cam["watermarked"], 1)
        self.assertIn("watermarked", json.loads(cam["flags"]))

    def test_resolution_and_source_tag_are_structured_not_free_text(self):
        rels = self.add_prints()
        hdr = next(r for r in rels if r["resolution"] == "2160p")
        self.assertEqual(json.loads(hdr["hdr"]), ["hdr10"])
        self.assertEqual(hdr["bit_depth"], 10)
        self.assertEqual(hdr["codec"], "h265")
        self.assertEqual(hdr["subtitle_mode"], "external")

    def test_repack_version_is_per_print_not_per_work(self):
        self.add_post("site-b", "https://b.test/repack-film/", clean_title="Repack Film",
                      year=2021, releases=[
                          {"release_title": "Repack Film (2021) 1080p WEB-DL v1",
                           "quality": "1080p"},
                          {"release_title": "Repack Film (2021) 1080p WEB-DL Repack",
                           "quality": "1080p"},
                      ])
        self.project()
        rels = self.releases(self.works("Repack Film", 2021)[0]["id"])
        self.assertEqual(len(rels), 2)
        versions = sorted(int(r["print_version"]) for r in rels)
        self.assertTrue(any(v > 0 for v in versions), f"no v1/repack parsed from {versions}")


class CoverageTests(ProjectionTestCase):
    """Packs, per-episode files and ranges are three different facts."""

    def series_releases(self, releases, title="Campus Beats", year=2020):
        self.add_post("site-a", f"https://a.test/{title.casefold().replace(' ', '-')}/",
                      clean_title=title, year=year, content_type="series",
                      releases=releases)
        self.project()
        return self.works(title, year)[0]

    def test_season_pack_is_one_release_covering_the_season(self):
        work = self.series_releases([
            {"release_title": "Campus Beats S01 Complete 720p", "season": "1",
             "episode": "Batch", "quality": "720p"},
        ])
        rel = self.releases(work["id"])[0]
        self.assertEqual(rel["coverage_type"], "season_pack")
        self.assertEqual(rel["season_number"], 1)
        eps = self.conn.execute(
            "SELECT COUNT(*) FROM cat_release_episodes WHERE release_id = ?",
            (rel["id"],)).fetchone()[0]
        self.assertEqual(eps, 0, "a pack must not fabricate episode rows")

    def test_per_episode_releases_create_one_episode_each(self):
        work = self.series_releases([
            {"release_title": f"Campus Beats S01E{n}", "season": "1", "episode": str(n),
             "quality": "720p"} for n in (1, 2, 3)
        ])
        eps = self.conn.execute(
            "SELECT number FROM cat_episodes WHERE work_id = ? ORDER BY number",
            (work["id"],)).fetchall()
        self.assertEqual([e["number"] for e in eps], [1, 2, 3])
        for rel in self.releases(work["id"]):
            self.assertEqual(rel["coverage_type"], "single_episode")
            linked = self.conn.execute(
                "SELECT COUNT(*) FROM cat_release_episodes WHERE release_id = ?",
                (rel["id"],)).fetchone()[0]
            self.assertEqual(linked, 1)

    def test_episode_range_expands_within_the_cap(self):
        work = self.series_releases([
            {"release_title": "Campus Beats E4-E7 720p", "season": "1",
             "episode": "4-7", "quality": "720p"},
        ])
        rel = self.releases(work["id"])[0]
        self.assertEqual(rel["coverage_type"], "episode_range")
        ords = [r["ordinal"] for r in self.conn.execute(
            "SELECT ordinal FROM cat_release_episodes WHERE release_id = ? ORDER BY ordinal",
            (rel["id"],)).fetchall()]
        self.assertEqual(ords, [4, 5, 6, 7])

    def test_giant_batch_range_does_not_fabricate_thousands_of_episodes(self):
        work = self.series_releases([
            {"release_title": "Campus Beats E1-E4000", "season": "1",
             "episode": "1-4000", "quality": "480p"},
        ])
        created = self.conn.execute(
            "SELECT COUNT(*) FROM cat_episodes WHERE work_id = ?", (work["id"],)).fetchone()[0]
        self.assertLessEqual(created, catalog_v2.MAX_ENUMERATED_EPISODES)

    def test_season_number_survives_the_S01_spelling(self):
        work = self.series_releases([
            {"release_title": "Campus Beats S02E05", "season": "S02", "episode": "05",
             "quality": "720p"},
        ])
        rel = self.releases(work["id"])[0]
        self.assertEqual(rel["season_number"], 2)

    def test_mixed_spelling_seasons_land_in_one_cat_season(self):
        """Releases filed as season '1' and 'S01' are one season in the
        projection, not two — the ingest spelling no longer splits it."""
        work = self.series_releases([
            {"release_title": "Campus Beats S01E01", "season": "1", "episode": "1",
             "quality": "720p"},
            {"release_title": "Campus Beats S01E02", "season": "S01", "episode": "E02",
             "quality": "720p"},
        ])
        seasons = self.conn.execute(
            "SELECT number FROM cat_seasons WHERE work_id = ? ORDER BY number",
            (work["id"],)).fetchall()
        self.assertEqual([s["number"] for s in seasons], [1])
        eps = self.conn.execute(
            "SELECT COUNT(*) FROM cat_episodes WHERE work_id = ?",
            (work["id"],)).fetchone()[0]
        self.assertEqual(eps, 2)

    def test_ongoing_season_rescrape_projects_to_one_work(self):
        """Two ledger rows of one ongoing season whose clean titles differ only
        by the episode count (S01E08 vs S01E09) are one work in the projection:
        the volatile count is stripped from the work key, not just the ledger key."""
        self.add_post("site-a", "https://a.test/one-piece-s01e08/",
                      clean_title="One Piece S01E08", year=2023,
                      content_type="ongoing_season",
                      releases=[{"release_title": "One Piece S01E08 720p",
                                 "season": "1", "episode": "8"}])
        first_id = self.conn.execute(
            "SELECT id FROM posts WHERE url = 'https://a.test/one-piece-s01e08/'"
        ).fetchone()[0]
        # A second ledger row for the re-scrape, filed the way a pre-fix ingest
        # would have filed it (its own key, its own episode count).
        self.conn.execute(
            "INSERT INTO posts (url, slug, title, clean_title, year, content_type,"
            " source_site, is_18_plus, canonical_key)"
            " SELECT 'https://a.test/one-piece-s01e09/', 'one-piece-s01e09',"
            " 'One Piece S01E09 (2023)', 'One Piece S01E09', year, content_type,"
            " source_site, is_18_plus, 'one-piece-s01e09_2023' FROM posts WHERE id = ?",
            (first_id,))
        self.conn.commit()
        self.project()
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM cat_works").fetchone()[0], 1,
            "the S01E08 and S01E09 pages are one work, not two")

    def test_multi_season_series_keeps_seasons_apart(self):
        work = self.series_releases([
            {"release_title": "Campus Beats S01E01", "season": "1", "episode": "1"},
            {"release_title": "Campus Beats S02E01", "season": "2", "episode": "1"},
        ])
        seasons = self.conn.execute(
            "SELECT number FROM cat_seasons WHERE work_id = ? ORDER BY number",
            (work["id"],)).fetchall()
        self.assertEqual([s["number"] for s in seasons], [1, 2])

    def test_movie_is_whole_work(self):
        self.add_post("site-a", "https://a.test/solo-film/", clean_title="Solo Film",
                      year=2018, releases=[{"release_title": "Solo Film 1080p"}])
        self.project()
        rel = self.releases(self.works("Solo Film", 2018)[0]["id"])[0]
        self.assertEqual(rel["coverage_type"], "whole_work")


class LinkTruthTests(ProjectionTestCase):
    """A link's kind and playability come from the URL, not from what a scraper hoped."""

    def one_work_with(self, sources):
        self.add_post("site-a", "https://a.test/link-film/", clean_title="Link Film",
                      year=2022, releases=[{
                          "release_title": "Link Film 1080p", "quality": "1080p",
                          "sources": sources}])
        self.project()
        return self.conn.execute(
            "SELECT * FROM cat_links WHERE work_id = (SELECT id FROM cat_works WHERE title='Link Film')"
            " ORDER BY url").fetchall()

    def src(self, service, url, **kw):
        return {"source_name": service, "service": service, "resource_id": kw.get("rid", "x"),
                "source_url": url, "final_url": kw.get("final_url", url),
                "playback_type": kw.get("playback_type", "direct"),
                "is_temporary": kw.get("is_temporary", 0), "status": kw.get("status", "active")}

    def test_direct_file_is_streamable(self):
        links = self.one_work_with([self.src("google_cdn", "https://video-downloads.googleusercontent.com/AAA")])
        self.assertEqual(links[0]["kind"], "cdn_direct")
        self.assertIn(links[0]["playability"], ("stream", "both"))

    def test_hls_manifest_is_stream(self):
        links = self.one_work_with([self.src("cdn", "https://cdn.test/master.m3u8")])
        self.assertEqual(links[0]["kind"], "hls_manifest")
        self.assertEqual(links[0]["playability"], "stream")
        self.assertEqual(links[0]["protocol"], "hls")

    def test_dash_manifest_is_its_own_medium_not_hls(self):
        """Audit Top-20 #1: an `.mpd` used to ride the HLS marker into
        `hls_manifest`, so Media3 was told to feed an MPD to the HLS reader —
        the same wrong-reader failure in a different spelling."""
        links = self.one_work_with([self.src("cdn", "https://cdn.test/stream/manifest.mpd")])
        self.assertEqual(links[0]["kind"], "dash_manifest")
        self.assertEqual(links[0]["playability"], "stream")
        self.assertEqual(links[0]["protocol"], "dash")

    def test_hoster_page_is_resolve_required_not_stream(self):
        links = self.one_work_with([self.src("gdtot", "https://new26.gdtot.dad/file/330578949")])
        self.assertEqual(links[0]["playability"], "resolve_required")
        self.assertNotEqual(links[0]["kind"], "cdn_direct")

    def test_embed_player_is_webview_only(self):
        links = self.one_work_with([self.src("vidsrc", "https://vidsrcme.su/embed/movie?tmdb=1")])
        self.assertEqual(links[0]["kind"], "embed")
        self.assertEqual(links[0]["playability"], "webview")

    def test_resolvable_embed_is_resolve_required_not_webview(self):
        # Session 107, Phase D item 6: these services carry a server-side
        # unwrapper (Stage-1 backend or Stage-2 branch), so the stored embed
        # page resolves to a real playlist or file — the app must be told to
        # resolve it, not that it cannot play at all.
        cases = [
            ("vidrift", "https://embed.vidrift.net/embed/movie/1"),
            ("vidbolt", "https://vidbolt.xyz/embed/movie/1"),
            ("filmu", "https://embed.filmu.in/e/abc123"),
            ("iqsmart", "https://streams.iqsmartgames.com/embed/abc"),
            ("cineverse", "https://rozgarlelo.modiplay.xyz/embed/abc"),
            ("streamtape", "https://streamtape.com/e/abc123"),
            ("mixdrop", "https://mixdrop.co/e/abc123"),
            ("voe", "https://voe.sx/e/abc123"),
            ("1xplayer", "https://1xplayer.top/embed/abc"),
            ("stream", "https://watch-online.mom/e/abc123"),
            ("streamwish", "https://streamwish.com/e/abc123"),
            ("vidout", "https://vidout.pages.dev/movie/tt12683756"),
            ("mxdrop", "https://mxdrop.to/e/abc123"),
        ]
        for service, url in cases:
            links = self.one_work_with([self.src(service, url)])
            self.assertEqual(links[0]["kind"], "embed", service)
            self.assertEqual(links[0]["playability"], "resolve_required", service)

    def test_animahd_player_row_is_server_resolvable(self):
        # Gate follow-up 2026-11-13: animahd-player carries a server-side
        # unwrapper (unwrap_animahd — Phase C items 5-7), so its rows are
        # server-resolvable. The stored shape is the site's own watch URL
        # (playback_type='url', is_temporary=1 — see import_animahd.py):
        # a cloud page the resolver runs first, never webview.
        links = self.one_work_with([self.src(
            "animahd-player",
            "https://animahd.com/player/?file_id=abc123&show_id=1&ep=1",
            playback_type="url", is_temporary=1)])
        self.assertEqual(links[0]["kind"], "cloud_page")
        self.assertEqual(links[0]["playability"], "resolve_required")

    def test_vidhide_url_is_already_resolve_required_by_shape(self):
        # vidhide and uploadflix were never embed-kind services
        # (`_EMBED_SERVICES` lists neither), so their URL shape — not the
        # resolvable set — decides: a cloud page the resolver must run
        # first. Their set membership only changes the v1 iframe mapping
        # (`viewer.link_view`).
        for service, url in (("vidhide", "https://vidhide.com/embed/abc123"),
                             ("uploadflix", "https://uploadflix.com/abc123")):
            links = self.one_work_with([self.src(service, url)])
            self.assertEqual(links[0]["kind"], "cloud_page", service)
            self.assertEqual(links[0]["playability"], "resolve_required", service)

    def test_file_like_url_of_a_resolvable_embed_still_needs_the_resolver(self):
        # The file-looking branch must not promise the player a URL the
        # embed page only pretends to be.
        links = self.one_work_with([self.src("streamtape",
                                             "https://streamtape.com/v/abc123/video.mp4")])
        self.assertEqual(links[0]["kind"], "embed")
        self.assertEqual(links[0]["playability"], "resolve_required")

    def test_unresolvable_embed_stays_webview(self):
        # vidsrc has no server-side unwrapper, so it stays honestly
        # unplayable in the app player. (vidout used to be listed here —
        # its playlist host did not resolve on VM DNS — but Phase C item 3
        # gave it a real chain, so it is "resolve_required" now and lives
        # in the test above.)
        links = self.one_work_with([self.src("vidsrc", "https://vidsrc.cc/embed/abc123")])
        self.assertEqual(links[0]["kind"], "embed")
        self.assertEqual(links[0]["playability"], "webview")

    def test_bridge_redirect_is_not_promised_to_the_player(self):
        links = self.one_work_with([self.src("hubcloud", "https://gpdl.hubcloud.ist/?id=abc")])
        self.assertEqual(links[0]["kind"], "bridge")
        self.assertEqual(links[0]["playability"], "none")

    def test_archive_link_is_download_only(self):
        links = self.one_work_with([self.src("hubcloud", "https://hubcloud.link/Show.S01.zip")])
        self.assertEqual(links[0]["playability"], "download")

    def test_empty_target_is_recorded_not_dropped(self):
        links = self.one_work_with([self.src("dead", "", final_url="")])
        self.assertEqual(links[0]["kind"], "dead_end")
        self.assertEqual(links[0]["playability"], "none")

    def test_dead_status_is_preserved(self):
        links = self.one_work_with([self.src("google_cdn",
                                             "https://video-downloads.googleusercontent.com/DEAD",
                                             status="dead")])
        self.assertEqual(links[0]["state"], "dead")
        self.assertLess(links[0]["rank_score"], 500)

    def test_a_dead_link_scores_zero_on_the_prior_and_trails_a_live_link(self):
        # Backend-loop item 14: the prior's -450 dead penalty did not do its
        # job — the bonuses stack to +800, so a dead tier-1 stream scored 350
        # and outranked a live unchecked link that must be resolved (220),
        # and _ordered_links sorts by rank_score alone, so the dead copy
        # became the print's best link. Dead (and expired) now score 0.
        links = self.one_work_with([
            self.src("google_cdn",
                     "https://video-downloads.googleusercontent.com/DEAD",
                     status="dead"),
            self.src("gdtot", "https://new26.gdtot.dad/file/330578949"),
        ])
        by_url = {row["final_url"]: row for row in links}
        dead = by_url["https://video-downloads.googleusercontent.com/DEAD"]
        live = by_url["https://new26.gdtot.dad/file/330578949"]
        self.assertEqual(dead["state"], "dead")
        self.assertEqual(dead["rank_score"], 0)
        self.assertEqual(live["state"], "unchecked")
        self.assertLess(dead["rank_score"], live["rank_score"])

    def test_dead_and_expired_links_are_not_counted_streamable_or_downloadable(self):
        # Backend-loop item 14: _finalize counted streamable/downloadable
        # from playability alone, so an expired link was counted playable
        # while its state said dead — one link, two verdicts. A print whose
        # stream links are dead/expired reports only its live copies, and
        # the link rows themselves are still counted (zero data loss).
        links = self.one_work_with([
            self.src("google_cdn",
                     "https://video-downloads.googleusercontent.com/DEAD",
                     status="dead"),
            self.src("google_cdn",
                     "https://video-downloads.googleusercontent.com/ROT",
                     status="expired"),
            self.src("google_cdn",
                     "https://video-downloads.googleusercontent.com/LIVE"),
        ])
        rel = self.conn.execute(
            "SELECT * FROM cat_releases WHERE work_id = (SELECT id FROM cat_works"
            " WHERE title = 'Link Film')").fetchone()
        # The counts are the live-only partition of the playability each link
        # row carries: only the LIVE copy may count as streamable (a 'both'
        # link would count as downloadable too, so that side is computed,
        # not guessed).
        live_stream = sum(1 for row in links
                          if row["state"] not in ("dead", "expired")
                          and row["playability"] in ("stream", "both"))
        live_down = sum(1 for row in links
                        if row["state"] not in ("dead", "expired")
                        and row["playability"]
                        in ("download", "both", "resolve_required"))
        self.assertEqual(rel["link_count"], 3)
        self.assertEqual(live_stream, 1)
        self.assertEqual(rel["streamable_count"], live_stream)
        self.assertEqual(rel["downloadable_count"], live_down)

    def test_ephemeral_links_rank_below_stable_ones(self):
        links = self.one_work_with([
            self.src("google_cdn", "https://video-downloads.googleusercontent.com/EPH",
                     is_temporary=1),
            self.src("google_cdn", "https://video-downloads.googleusercontent.com/KEEP"),
        ])
        by_final = {l["final_url"].rsplit("/", 1)[-1]: l for l in links}
        self.assertLess(by_final["EPH"]["rank_score"], by_final["KEEP"]["rank_score"])

    def test_duplicate_url_is_collapsed_but_release_keeps_every_distinct_link(self):
        self.add_post("site-a", "https://a.test/dup-film/", clean_title="Dup Film", year=2021,
                      releases=[
                          {"release_title": "Dup Film 1080p", "quality": "1080p",
                           "sources": [self.src("g", "https://video-downloads.googleusercontent.com/ONE"),
                                       self.src("g", "https://video-downloads.googleusercontent.com/ONE"),
                                       self.src("g", "https://video-downloads.googleusercontent.com/TWO")]},
                      ])
        self.project()
        rel = self.releases(self.works("Dup Film", 2021)[0]["id"])[0]
        self.assertEqual(rel["link_count"], 2)


    def test_counts_are_the_links_that_exist_including_a_print_with_none(self):
        """The roll-up is a grouped pass over `cat_links`, not a per-print subquery.

        Two things that rewrite could silently break: a print with no links keeps its
        NOT NULL DEFAULT 0 instead of being left unstamped, and the streamable /
        downloadable partition is exactly what the link rows say (a `both` link counts
        in each, a `resolve_required` only in downloadable).
        """
        self.add_post("site-a", "https://a.test/counted-film/", clean_title="Counted Film",
                      year=2022, releases=[
                          {"release_title": "Counted Film 1080p", "quality": "1080p",
                           "sources": [self.src("cdn", "https://video-downloads.googleusercontent.com/S1"),
                                       self.src("cdn", "https://video-downloads.googleusercontent.com/S2"),
                                       self.src("dl", "https://download.test/f.bin")]},
                          {"release_title": "Counted Film 480p", "quality": "480p",
                           "sources": []},
                      ])
        self.project()
        for rel in self.releases(self.works("Counted Film", 2022)[0]["id"]):
            rows = self.conn.execute(
                "SELECT playability FROM cat_links WHERE release_id = ?",
                (rel["id"],)).fetchall()
            playable = [r[0] for r in rows]
            self.assertEqual(
                rel["link_count"], len(playable),
                f"{rel['label']}: link_count must be the links that exist")
            self.assertEqual(
                rel["streamable_count"],
                sum(1 for p in playable if p in ("stream", "both")))
            self.assertEqual(
                rel["downloadable_count"],
                sum(1 for p in playable if p in ("download", "both", "resolve_required")))
        labels = {rel["label"]: rel for rel in self.releases(self.works("Counted Film", 2022)[0]["id"])}
        bare = [rel for rel in labels.values() if rel["link_count"] == 0]
        self.assertTrue(bare, "the source-less 480p print must exist with zero links")
        self.assertEqual(bare[0]["streamable_count"], 0)
        self.assertEqual(bare[0]["downloadable_count"], 0)


class LinkStateVocabularyTests(ProjectionTestCase):
    """`download_sources.status` is wider than `cat_links.state`; the fold is the contract.

    A scraper writes 'unverified' for a source nobody probed, which is honest in the
    ledger and illegal on the wire. These tests hold the projection to its closed
    vocabulary and tie it to the same set the full-catalog audit checks, so the two
    cannot drift apart and grade a leak as passing.
    """

    def src(self, status, suffix):
        url = f"https://video-downloads.googleusercontent.com/{suffix}"
        return {"source_name": "google_cdn", "service": "google_cdn", "resource_id": "x",
                "source_url": url, "final_url": url, "playback_type": "direct",
                "is_temporary": 0, "status": status}

    def project_statuses(self, *pairs):
        """Ingest one work whose sources carry the given ledger words, then project."""
        sources = [self.src(status, suffix) for status, suffix in pairs]
        self.add_post("site-a", "https://a.test/vocab-film/", clean_title="Vocab Film",
                      year=2021, releases=[{"release_title": "Vocab Film 1080p",
                                             "quality": "1080p", "sources": sources}])
        self.project()
        return {row["url"].rsplit("/", 1)[-1]: row["state"] for row in self.conn.execute(
            "SELECT url, state FROM cat_links WHERE work_id = "
            "(SELECT id FROM cat_works WHERE title='Vocab Film')")}

    def test_unverified_without_evidence_projects_as_unchecked(self):
        state = self.project_statuses(("unverified", "UNV"))["UNV"]
        self.assertEqual(state, "unchecked")

    def test_unverified_with_measured_evidence_is_promoted(self):
        self.project_statuses(("unverified", "UNV"))
        self.conn.execute(
            "UPDATE download_sources SET last_checked_at = '2026-10-29 12:00:00'"
            " WHERE status = 'unverified'")
        self.project()
        row = self.conn.execute(
            "SELECT state FROM cat_links WHERE work_id = "
            "(SELECT id FROM cat_works WHERE title='Vocab Film')").fetchone()
        self.assertEqual(row["state"], "active")

    def test_a_word_outside_both_vocabularies_never_reaches_the_wire(self):
        """An invented verdict means 'nobody looked', not 'a state the wire can carry'."""
        state = self.project_statuses(("busted", "BST"))["BST"]
        self.assertEqual(state, "unchecked")

    def test_verdicts_the_ledger_already_knows_survive_the_fold(self):
        states = self.project_statuses(("dead", "DED"), ("expired", "EXP"),
                                        ("unknown", "UNK"))
        self.assertEqual(states, {"DED": "dead", "EXP": "expired", "UNK": "unknown"})

    def test_projection_carries_only_closed_vocabulary_states(self):
        self.project_statuses(("unverified", "UNV"), ("active", "ACT"), ("dead", "DED"),
                              ("busted", "BST"), ("expired", "EXP"), ("unknown", "UNK"))
        offenders = self.conn.execute(
            "SELECT state, COUNT(*) AS n FROM cat_links"
            " WHERE state NOT IN ({}) GROUP BY state"
            .format(",".join("?" * len(validate_catalog_full.PROJECTION_STATES))),
            tuple(sorted(validate_catalog_full.PROJECTION_STATES))).fetchall()
        self.assertEqual(
            sorted((row["state"], row["n"]) for row in offenders), [],
            "projection carries a state the full-catalog audit would reject")


class RollupAndSafetyTests(ProjectionTestCase):
    def test_projection_is_idempotent_and_rebuildable(self):
        self.add_post("site-a", "https://a.test/steady-film/", clean_title="Steady Film",
                      year=2019, releases=[
                          {"release_title": "Steady Film 1080p", "quality": "1080p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "cdn", "https://video-downloads.googleusercontent.com/S")]}])
        first = self.project()
        before = {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("cat_works", "cat_releases", "cat_links", "cat_seasons")}
        second = catalog_v2.project(self.conn, rev=2, verbose=False)
        after = {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                 for t in ("cat_works", "cat_releases", "cat_links", "cat_seasons")}
        self.assertEqual(before, after)
        self.assertEqual(first["releases"], second["releases"])
        self.assertEqual(first["links"], second["links"])

    def test_identical_release_rows_collapse_but_links_survive(self):
        self.add_post("site-a", "https://a.test/mirror-film/", clean_title="Mirror Film",
                      year=2020, releases=[
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "a", "https://video-downloads.googleusercontent.com/A")]},
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "b", "https://video-downloads.googleusercontent.com/B")]},
                      ])
        summary = self.project()
        rels = self.releases(self.works("Mirror Film", 2020)[0]["id"])
        self.assertEqual(len(rels), 1)
        self.assertEqual(summary["release_dups"], 1)
        self.assertEqual(rels[0]["link_count"], 2)

    def test_projector_writes_ledger_release_map_for_renumbered_prints(self):
        """Session 107 (item 1): the projector writes kind='ledger_release'
        rows (legacy `releases.id` -> `cat_releases.id`) for every print
        whose cat id differs from its ledger id, so the play path can
        translate a legacy id instead of pressing the wrong film. The
        two identical Mirror Film prints collapse onto one cat print, so
        the second ledger id must map to the first print's cat id."""
        self.add_post("site-a", "https://a.test/mirror-film/", clean_title="Mirror Film",
                      year=2020, releases=[
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "a", "https://video-downloads.googleusercontent.com/A")]},
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "b", "https://video-downloads.googleusercontent.com/B")]},
                      ])
        summary = self.project()
        self.assertEqual(summary["release_dups"], 1)
        ledger = self.conn.execute("SELECT id FROM releases ORDER BY id").fetchall()
        self.assertEqual(len(ledger), 2)
        cat = self.releases(self.works("Mirror Film", 2020)[0]["id"])
        self.assertEqual(len(cat), 1)
        rows = self.conn.execute(
            "SELECT old_id, new_id, rev FROM cat_id_map "
            "WHERE kind = 'ledger_release'").fetchall()
        by_old = {int(r["old_id"]): int(r["new_id"]) for r in rows}
        # The second ledger release was renumbered onto the first print.
        self.assertEqual(by_old[int(ledger[1]["id"])], int(cat[0]["id"]))
        self.assertEqual(rows[0]["rev"], summary["catalog_rev"])
        # The unchanged first release needs no row: the translator falls
        # back to the id as given, which is the same print.
        self.assertNotIn(int(ledger[0]["id"]), by_old)
        self.assertEqual(summary["ledger_release_mapped"], 1)

    def test_projector_prunes_ledger_release_map_for_deleted_release(self):
        """The 1-8 durable fix: a ledger release deleted from `releases`
        after an earlier rev leaves its `ledger_release` map row behind
        (append-only, never in `_reset`), so the translator keeps resolving
        the dead id to a wrong print. The next projection must prune the
        stale row, and the translator must fall back to the id as given."""
        self.add_post("site-a", "https://a.test/mirror-film/", clean_title="Mirror Film",
                      year=2020, releases=[
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "a", "https://video-downloads.googleusercontent.com/A")]},
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "b", "https://video-downloads.googleusercontent.com/B")]},
                      ])
        summary = self.project()
        self.assertEqual(summary.get("ledger_release_pruned", 0), 0)
        ledger = self.conn.execute("SELECT id FROM releases ORDER BY id").fetchall()
        self.assertEqual(len(ledger), 2)
        stale_id = int(ledger[1]["id"])
        rows = self.conn.execute(
            "SELECT old_id, new_id FROM cat_id_map "
            "WHERE kind = 'ledger_release'").fetchall()
        by_old = {int(r["old_id"]): int(r["new_id"]) for r in rows}
        self.assertIn(stale_id, by_old)
        # The source removed the second print: delete its ledger row.
        self.conn.execute("DELETE FROM releases WHERE id = ?", (stale_id,))
        self.conn.commit()
        summary = self.project()
        rows = self.conn.execute(
            "SELECT old_id, new_id FROM cat_id_map "
            "WHERE kind = 'ledger_release'").fetchall()
        by_old = {int(r["old_id"]): int(r["new_id"]) for r in rows}
        self.assertNotIn(stale_id, by_old)
        self.assertEqual(summary.get("ledger_release_pruned"), 1)
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn, stale_id), stale_id)

    def test_prune_does_not_delete_rows_for_existing_releases(self):
        """The prune only removes rows for *deleted* releases: re-projecting
        without deleting anything must leave the map exactly as it was
        (the changed-only write is pinned by the test above; this pins that
        the prune does not break it)."""
        self.add_post("site-a", "https://a.test/mirror-film/", clean_title="Mirror Film",
                      year=2020, releases=[
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "a", "https://video-downloads.googleusercontent.com/A")]},
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "b", "https://video-downloads.googleusercontent.com/B")]},
                      ])
        self.project()
        before = {int(r["old_id"]): int(r["new_id"]) for r in self.conn.execute(
            "SELECT old_id, new_id FROM cat_id_map "
            "WHERE kind = 'ledger_release'").fetchall()}
        self.assertEqual(len(before), 1)
        summary = self.project()
        self.assertEqual(summary.get("ledger_release_pruned", 0), 0)
        after = {int(r["old_id"]): int(r["new_id"]) for r in self.conn.execute(
            "SELECT old_id, new_id FROM cat_id_map "
            "WHERE kind = 'ledger_release'").fetchall()}
        self.assertEqual(after, before)
        # The unchanged first release still needs no row.
        ledger = self.conn.execute("SELECT id FROM releases ORDER BY id").fetchall()
        self.assertNotIn(int(ledger[0]["id"]), after)

    def test_deleted_ledger_release_falls_back_to_cat_id(self):
        """The 22928 case end to end: ledger id 2 is Mirror Film's duplicate
        print (mapped 2 -> 1), but cat id 2 is Other Film's print — the same
        number in two id spaces. Once ledger 2 is deleted, the stale row
        must be pruned and the translator must fall back to the id as given
        (cat 2, Other Film), not to the mapped target (cat 1, Mirror Film)."""
        self.add_post("site-a", "https://a.test/mirror-film/", clean_title="Mirror Film",
                      year=2020, releases=[
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "a", "https://video-downloads.googleusercontent.com/A")]},
                          {"release_title": "Mirror Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "b", "https://video-downloads.googleusercontent.com/B")]},
                      ])
        self.add_post("site-b", "https://b.test/other-film/", clean_title="Other Film",
                      year=2021, releases=[
                          {"release_title": "Other Film 1080p", "quality": "1080p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "c", "https://video-downloads.googleusercontent.com/C")]},
                      ])
        summary = self.project()
        self.assertEqual(summary.get("ledger_release_pruned", 0), 0)
        ledger = self.conn.execute("SELECT id FROM releases ORDER BY id").fetchall()
        self.assertEqual(len(ledger), 3)
        stale_id = int(ledger[1]["id"])
        other_cat = self.releases(self.works("Other Film", 2021)[0]["id"])[0]
        self.assertEqual(int(other_cat["id"]), stale_id)
        rows = self.conn.execute(
            "SELECT old_id, new_id FROM cat_id_map "
            "WHERE kind = 'ledger_release'").fetchall()
        by_old = {int(r["old_id"]): int(r["new_id"]) for r in rows}
        self.assertIn(stale_id, by_old)
        # Pre-fix the translator would follow the stale row to Mirror Film.
        self.assertNotEqual(
            catalog_api.translate_legacy_release_id(self.conn, stale_id),
            int(other_cat["id"]))
        self.conn.execute("DELETE FROM releases WHERE id = ?", (stale_id,))
        self.conn.commit()
        summary = self.project()
        rows = self.conn.execute(
            "SELECT old_id, new_id FROM cat_id_map "
            "WHERE kind = 'ledger_release'").fetchall()
        by_old = {int(r["old_id"]): int(r["new_id"]) for r in rows}
        self.assertNotIn(stale_id, by_old)
        self.assertEqual(summary.get("ledger_release_pruned"), 1)
        # The row for the surviving release (ledger 3 -> cat 2) is untouched.
        self.assertIn(int(ledger[2]["id"]), by_old)
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn, stale_id), stale_id)
        # And the id as given is still Other Film's print.
        other_cat = self.releases(self.works("Other Film", 2021)[0]["id"])[0]
        self.assertEqual(int(other_cat["id"]), stale_id)

    def test_legacy_release_id_plays_the_right_film_not_the_number(self):
        """Session 107 (item 1): the wrong-film bug, end to end. Two
        identical Alpha prints collapse onto one cat print, so every
        later ledger id sits one below its cat id — legacy 3 is Alpha
        720p while cat print 3 is Beta 1080p. Pressing legacy 3 raw
        plays Beta; through the translator + play_bundle it plays
        Alpha 720p."""
        self.add_post("site-a", "https://a.test/alpha-film/", clean_title="Alpha Film",
                      year=2024, releases=[
                          {"release_title": "Alpha Film 1080p", "quality": "1080p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "a", "https://video-downloads.googleusercontent.com/A1")]},
                          {"release_title": "Alpha Film 1080p", "quality": "1080p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "b", "https://video-downloads.googleusercontent.com/A2")]},
                          {"release_title": "Alpha Film 720p", "quality": "720p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "c", "https://video-downloads.googleusercontent.com/A3")]},
                      ])
        self.add_post("site-b", "https://b.test/beta-film/", clean_title="Beta Film",
                      year=2024, releases=[
                          {"release_title": "Beta Film 1080p", "quality": "1080p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "d", "https://video-downloads.googleusercontent.com/B1")]},
                      ])
        summary = self.project()
        self.assertEqual(summary["release_dups"], 1)
        self.assertEqual(summary["ledger_release_mapped"], 3)
        ledger_ids = [int(r["id"]) for r in self.conn.execute(
            "SELECT id FROM releases ORDER BY id").fetchall()]
        self.assertEqual(len(ledger_ids), 4)
        legacy_720 = ledger_ids[2]
        alpha_work = int(self.works("Alpha Film", 2024)[0]["id"])
        beta_work = int(self.works("Beta Film", 2024)[0]["id"])
        alpha_720 = [r for r in self.releases(alpha_work)
                     if "720p" in (r["label"] or "")][0]
        beta_1080 = self.releases(beta_work)[0]
        # The renumbering really happened: legacy 3 is not cat print 3.
        self.assertNotEqual(legacy_720, int(alpha_720["id"]))
        self.assertEqual(int(beta_1080["id"]), legacy_720)
        # Without translation, cat print 3 is Beta — the wrong film.
        raw = catalog_api.release_detail(self.conn, release_id=legacy_720)
        self.assertEqual(raw["work"]["title"], "Beta Film")
        # With translation, legacy 3 resolves to the Alpha 720p print.
        self.assertEqual(
            catalog_api.translate_legacy_release_id(self.conn, legacy_720),
            int(alpha_720["id"]))
        bundle = catalog_api.play_bundle(self.conn, release_id=legacy_720)
        self.assertTrue(bundle["ok"], bundle)
        self.assertEqual(bundle["work_id"], alpha_work)
        self.assertEqual(bundle["release_id"], int(alpha_720["id"]))
        self.assertIn("720p", bundle["print_label"])

    def test_adult_work_is_flagged_for_display_filtering(self):
        self.add_post("site-a", "https://a.test/adult-film/", clean_title="Adult Film",
                      year=2024, is_18_plus=1)
        self.project()
        self.assertEqual(self.works("Adult Film", 2024)[0]["is_18_plus"], 1)

    def test_animated_is_typed_as_anime(self):
        self.add_post("site-a", "https://a.test/toon-show/", clean_title="Toon Show",
                      year=2024, content_type="series", is_animated=1)
        self.project()
        self.assertEqual(self.works("Toon Show", 2024)[0]["work_type"], "anime")

    def test_animation_is_rolled_up_over_every_page_not_just_the_head(self):
        """The ledger is read `ORDER BY p.id`, so `site-a` below is the head post —
        and it does not know the show is animated. Type and facet must come from the
        work's pages together, the way `is_18_plus` already does; otherwise which
        site happened to win the merge decides whether the Anime filter finds it."""
        self.add_post("site-a", "https://a.test/toon-boat/", clean_title="Toon Boat",
                      year=2024, content_type="series", is_animated=0)
        self.add_post("rareanimes", "https://r.test/toon-boat/", clean_title="Toon Boat",
                      year=2024, content_type="series", is_animated=1)
        self.project()
        work = self.works("Toon Boat", 2024)[0]
        self.assertEqual(work["is_animated"], 1)
        self.assertEqual(work["work_type"], "anime")

    def test_a_work_no_page_calls_animated_stays_unflagged(self):
        self.add_post("site-a", "https://a.test/straight-film/", clean_title="Straight Film",
                      year=2024)
        self.add_post("site-b", "https://b.test/straight-film/", clean_title="Straight Film",
                      year=2024)
        self.project()
        self.assertEqual(self.works("Straight Film", 2024)[0]["is_animated"], 0)

    def test_every_work_gets_a_default_free_entitlement(self):
        self.add_post("site-a", "https://a.test/free-film/", clean_title="Free Film", year=2023)
        self.project()
        row = _row(self.conn,
                   "SELECT model, ownership FROM cat_entitlements WHERE work_id = (SELECT id FROM cat_works WHERE title='Free Film')")
        self.assertEqual((row["model"], row["ownership"]), ("free", "permanent"))

    def test_best_release_is_chosen_from_streamable_prints_only(self):
        self.add_post("site-a", "https://a.test/one-show/", clean_title="One Show",
                      year=2021, content_type="series", releases=[
                          {"release_title": "One Show S01E01 4K BluRay", "season": "1",
                           "episode": "1", "quality": "2160p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "c", "https://video-downloads.googleusercontent.com/HQ")]},
                          {"release_title": "One Show S01E01 CAM", "season": "1", "episode": "1",
                           "quality": "480p",
                           "sources": [LinkTruthTests.src(
                               LinkTruthTests, "c", "https://video-downloads.googleusercontent.com/LQ")]},
                      ])
        self.project()
        work = self.works("One Show", 2021)[0]
        episode = _row(self.conn,
                       "SELECT * FROM cat_episodes WHERE work_id = ? AND number = 1", work["id"])
        best = self.conn.execute("SELECT label FROM cat_releases WHERE id = ?",
                                 (episode["best_release_id"],)).fetchone()[0]
        self.assertIn("4K", best)
        self.assertEqual(episode["absolute_number"], 1)

    def test_offset_ledger_survives_a_rebuild(self):
        """Learned pack offsets are operator data: re-projecting must not lose them."""
        self.add_post("site-a", "https://a.test/batch-show/", clean_title="Batch Show",
                      year=2019, content_type="series", releases=[
                          {"release_title": "Batch Show E1-E3", "season": "1",
                           "episode": "1-3", "quality": "720p"}])
        self.project()
        work = self.works("Batch Show", 2019)[0]
        work_key = work["work_key"]
        catalog_v2.record_offset(self.conn, work_key=work_key, season_number=1,
                                 episode_number=2, offset_seconds=1400,
                                 release_label="", chapter_title="Episode 2")
        catalog_v2.project(self.conn, rev=2, verbose=False)
        rows = self.conn.execute(
            """
            SELECT re.offset_seconds, re.chapter_title FROM cat_release_episodes re
            JOIN cat_releases r ON r.id = re.release_id
            JOIN cat_episodes e ON e.id = re.episode_id
            WHERE r.work_id = (SELECT id FROM cat_works WHERE work_key = ?) AND e.number = 2
            """, (work_key,)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["offset_seconds"], 1400)
        self.assertEqual(rows[0]["chapter_title"], "Episode 2")

    def test_repeated_offset_report_confirms_instead_of_multiplying(self):
        self.add_post("site-a", "https://a.test/twice-show/", clean_title="Twice Show",
                      year=2019, content_type="series", releases=[
                          {"release_title": "Twice Show E1-E2", "season": "1",
                           "episode": "1-2", "quality": "720p"}])
        self.project()
        key = self.works("Twice Show", 2019)[0]["work_key"]
        for _ in range(3):
            catalog_v2.record_offset(self.conn, work_key=key, season_number=1,
                                     episode_number=1, offset_seconds=900)
        row = _row(self.conn,
                   "SELECT offset_seconds, confirmed_by FROM cat_offsets WHERE work_key = ?", key)
        self.assertEqual(row["offset_seconds"], 900)
        self.assertEqual(row["confirmed_by"], 3)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_offsets WHERE work_key = ?", (key,)).fetchone()[0], 1)


class EvidenceWriteBackTests(ProjectionTestCase):
    """`apply_evidence()` folds measured probes onto `cat_links` (§6.2, gap G-7).

    Every case here is about the honest direction of travel: a link's row must
    carry what a probe actually saw — never what the projector guessed — and must
    never disappear because the measurement came back bad.
    """

    CDN = "https://video-downloads.googleusercontent.com/"

    def src(self, url, **kw):
        return {"source_name": "g", "service": kw.get("service", "google_cdn"),
                "resource_id": "x", "source_url": url,
                "final_url": kw.get("final_url", url),
                "playback_type": kw.get("playback_type", "direct"),
                "is_temporary": kw.get("is_temporary", 0), "status": "active"}

    def film(self, title, urls, **kw):
        """Project one movie whose print has exactly `urls` links, in order."""
        year = kw.pop("year", 2024)
        self.add_post("site-a", f"https://a.test/{title.lower().replace(' ', '-')}/",
                      clean_title=title, year=year, releases=[
                          {"release_title": f"{title} 1080p", "quality": "1080p",
                           "sources": [self.src(url) for url in urls]}], **kw)
        self.project()
        return self.conn.execute(
            "SELECT * FROM cat_links WHERE work_id = (SELECT id FROM cat_works WHERE title = ?)"
            " ORDER BY id", (title,)).fetchall()

    def probe(self, url, **kw):
        ok = kw.pop("ok", True)
        kw.setdefault("protocol", "progressive" if ok else "unusable")
        kw.setdefault("http_status", 206 if ok else 404)
        if ok:
            kw.setdefault("content_type", "video/mp4")
            kw.setdefault("size_bytes", 750000000)
            kw.setdefault("streamable", True)
            kw.setdefault("downloadable", True)
        else:
            kw.setdefault("error", f"http_{kw['http_status']}")
        return link_health.ProbeResult(
            url=url, ok=ok, latency_ms=kw.pop("latency_ms", 100),
            download_speed_mbps=kw.pop("speed", 12.0),
            accepts_ranges=kw.pop("accepts_ranges", True),
            resumable=kw.pop("resumable", ok),
            cors_open=kw.pop("cors_open", True),
            checked_at=kw.pop("checked_at", 1000.0), **kw)

    def link_row(self, link_id):
        return _row(self.conn, "SELECT * FROM cat_links WHERE id = ?", link_id)

    def meta(self, key):
        row = self.conn.execute("SELECT value FROM cat_projection_meta WHERE key = ?",
                                 (key,)).fetchone()
        return row["value"] if row else None

    # ---- the prior, and what measurement replaces --------------------------- #
    def test_no_evidence_leaves_the_structural_prior_untouched(self):
        links = self.film("Prior Film", [self.CDN + "P"])
        before = dict(self.link_row(links[0]["id"]))
        summary = catalog_v2.apply_evidence(self.conn)
        self.assertEqual(summary["links_scanned"], 0)
        self.assertEqual(summary["links_updated"], 0)
        self.assertEqual(dict(self.link_row(links[0]["id"])), before)
        self.assertIsNone(before["latency_ms"])
        self.assertIsNone(before["last_evidence_at"])
        self.assertEqual(before["state"], "unchecked")
        self.assertEqual(self.meta("health"), "0")   # rev exists, and says "nothing measured"

    def test_one_good_probe_makes_the_link_measured_and_outrank_its_prior(self):
        links = self.film("Live Film", [self.CDN + "G"])
        link_id = links[0]["id"]
        prior = links[0]["rank_score"]
        probe = self.probe(self.CDN + "G", latency_ms=100, speed=12.0, checked_at=1500.0)
        summary = catalog_v2.apply_evidence(self.conn, [probe])
        row = self.link_row(link_id)
        self.assertEqual(summary["links_updated"], 1)
        self.assertEqual(summary["measured_links"], 1)
        self.assertEqual(summary["evidence_added"], 1)
        self.assertGreater(row["rank_score"], prior)
        self.assertEqual(row["rank_score"], link_health.score_link(
            probe, service_tier=row["tier"], is_temporary=row["ephemeral"]))
        self.assertEqual(row["state"], "active")
        self.assertEqual((row["latency_ms"], row["speed_mbps"]), (100, 12.0))
        self.assertEqual((row["accepts_ranges"], row["resumable"], row["cors_open"]),
                         (1, 1, 1))
        self.assertEqual(row["http_status"], 206)
        self.assertEqual(row["content_type"], "video/mp4")
        self.assertEqual(row["size_bytes"], 750000000)
        self.assertEqual(row["last_evidence_at"], 1500.0)
        self.assertEqual(self.meta("health"), "1")   # §16.2: the health group moved
        self.assertEqual(json.loads(self.meta("links_by_state")), {"active": 1})

    def test_measured_dead_link_sinks_below_a_live_peer_and_survives(self):
        links = self.film("Pair Film", [self.CDN + "LIVE", self.CDN + "DEAD"])
        good, bad = links[0]["id"], links[1]["id"]
        catalog_v2.apply_evidence(self.conn, [
            self.probe(self.CDN + "LIVE", checked_at=1000.0),
            # 1-10: a 503 is flaky, so the dead side needs three of them
            # across two days — one alone only holds the link.
            self.probe(self.CDN + "DEAD", ok=False, http_status=503, latency_ms=0,
                       speed=0.0, accepts_ranges=False, resumable=False, cors_open=False,
                       checked_at=1000.0),
            self.probe(self.CDN + "DEAD", ok=False, http_status=503, latency_ms=0,
                       speed=0.0, accepts_ranges=False, resumable=False, cors_open=False,
                       checked_at=2000.0),
            self.probe(self.CDN + "DEAD", ok=False, http_status=503, latency_ms=0,
                       speed=0.0, accepts_ranges=False, resumable=False, cors_open=False,
                       checked_at=89400.0),
        ])
        live, dead = self.link_row(good), self.link_row(bad)
        self.assertEqual((live["state"], dead["state"]), ("active", "dead"))
        self.assertEqual(dead["rank_score"], 0)
        self.assertGreater(live["rank_score"], dead["rank_score"])
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_links").fetchone()[0], 2)   # never dropped
        self.assertEqual(self.link_row(bad)["http_status"], 503)

    def test_403_is_token_rot_not_death(self):
        links = self.film("Rot Film", [self.CDN + "ROT"])
        catalog_v2.apply_evidence(self.conn, [
            self.probe(self.CDN + "ROT", ok=False, http_status=403, latency_ms=90,
                       speed=0.0, accepts_ranges=False, resumable=False)])
        row = self.link_row(links[0]["id"])
        self.assertEqual(row["state"], "expired")
        self.assertEqual(row["rank_score"], 0)
        self.assertEqual(row["http_status"], 403)

    def test_aged_evidence_never_marks_a_link_dead(self):
        """Years old is stale, not dead: only a measured failure changes state."""
        links = self.film("Old Film", [self.CDN + "A", self.CDN + "B"])
        old, fresh = links[0]["id"], links[1]["id"]
        catalog_v2.apply_evidence(self.conn, [
            self.probe(self.CDN + "A", checked_at=1000.0),           # 1970
            self.probe(self.CDN + "B", checked_at=time.time()),
        ])
        self.assertEqual(self.link_row(old)["state"], "active")
        self.assertEqual(self.link_row(fresh)["state"], "active")
        self.assertGreater(self.link_row(old)["rank_score"], 0)
        self.assertEqual(self.link_row(old)["last_evidence_at"], 1000.0)

    def test_refused_probe_is_not_a_verdict(self):
        links = self.film("Guard Film", [self.CDN + "SEC"])
        before = dict(self.link_row(links[0]["id"]))
        summary = catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "SEC", ok=False, http_status=0, protocol="unusable",
            error="blocked_target", latency_ms=0, speed=0.0, accepts_ranges=False,
            resumable=False, cors_open=False)])
        row = self.link_row(links[0]["id"])
        self.assertEqual(summary["links_updated"], 0)
        self.assertEqual(row["state"], before["state"])
        self.assertEqual(row["rank_score"], before["rank_score"])
        self.assertIsNone(row["last_evidence_at"])
        self.assertEqual(summary["evidence_added"], 1)   # journaled, just not a verdict

    def test_client_report_without_a_probe_keeps_the_prior_scale(self):
        links = self.film("Played Film", [self.CDN + "RPT"])
        self.conn.execute(
            "INSERT INTO cat_link_evidence (link_id, probed_at, ok, latency_ms, error)"
            " VALUES (?, ?, 1, 55, NULL)", (links[0]["id"], 2000.0))
        summary = catalog_v2.apply_evidence(self.conn)
        row = self.link_row(links[0]["id"])
        self.assertEqual(summary["measured_links"], 0)
        self.assertEqual(row["state"], "active")
        self.assertEqual(row["latency_ms"], 55)
        self.assertEqual(row["last_evidence_at"], 2000.0)
        # the prior ladder, with the state the report just earned: 500+150+100+100
        self.assertEqual(row["rank_score"], 850)
        self.assertNotEqual(row["rank_score"], links[0]["rank_score"])

    # ---- the rolling blend -------------------------------------------------- #
    def test_ewma_blends_two_samples_the_documented_way(self):
        links = self.film("Flap Film", [self.CDN + "EW"])
        link_id = links[0]["id"]
        catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "EW", latency_ms=100, speed=12.0, checked_at=1000.0)])
        first = self.link_row(link_id)
        catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "EW", latency_ms=300, speed=4.0, checked_at=2000.0)])
        second = self.link_row(link_id)
        self.assertEqual(first["latency_ms"], 100)                 # seeds the record
        self.assertEqual(second["latency_ms"], 180)                # 100*.6 + 300*.4
        self.assertAlmostEqual(second["speed_mbps"], 8.8, places=4)  # 12*.6 + 4*.4
        self.assertEqual(second["last_evidence_at"], 2000.0)
        # a timeout measures no timing at all, so the blend must not average a fake 0 in
        catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "EW", ok=False, http_status=0, error="timeout", latency_ms=0,
            speed=0.0, accepts_ranges=False, resumable=False, cors_open=False,
            checked_at=3000.0)])
        third = self.link_row(link_id)
        self.assertEqual(third["latency_ms"], 180)
        self.assertAlmostEqual(third["speed_mbps"], 8.8, places=4)
        # 1-10: one timeout only holds the link — it stays active until a
        # second failure on another day corroborates it.
        self.assertEqual(third["state"], "active")
        self.assertEqual(third["rank_score"], 0)

    def test_rolling_state_follows_the_newest_verdict_not_the_majority(self):
        links = self.film("Recover Film", [self.CDN + "RC"])
        link_id = links[0]["id"]
        # 1-10: the first two failures only hold the link (state stays
        # active); the third, on the next day, corroborates it to dead; a
        # success then revives it. A 500 is flaky, so the run needs three
        # of them across two days. State follows the newest *corroborated*
        # verdict.
        for checked, ok, expected in ((1000.0, True, "active"),
                                      (2000.0, False, "active"),
                                      (3000.0, False, "active"),
                                      (89400.0, False, "dead"),
                                      (176400.0, True, "active")):
            catalog_v2.apply_evidence(self.conn, [self.probe(
                self.CDN + "RC", ok=ok, http_status=206 if ok else 500,
                latency_ms=100, checked_at=checked)])
            state = self.link_row(link_id)["state"]
            self.assertEqual(state, expected)
        # and a replay of the whole journal from scratch lands on the same answer
        catalog_v2.ensure_schema(self.conn)
        rebuilt = catalog_v2.apply_evidence(self.conn, link_ids=[link_id])
        self.assertEqual(rebuilt["links_updated"], 0)

    def test_fold_single_404_holds_state(self):
        """1-10: one measured 404 records its facts but never flips state."""
        links = self.film("Hold Film", [self.CDN + "H1"])
        link_id = links[0]["id"]
        catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "H1", ok=False, http_status=404, checked_at=1000.0)])
        row = self.link_row(link_id)
        self.assertEqual(row["state"], "unchecked", "facts move, state doesn't")
        self.assertEqual(row["http_status"], 404)
        self.assertEqual(row["latency_ms"], 100, "timings still move on a hold")

    def test_fold_second_404_next_day_flips_dead(self):
        links = self.film("Flip Film", [self.CDN + "F1"])
        link_id = links[0]["id"]
        catalog_v2.apply_evidence(self.conn, [
            self.probe(self.CDN + "F1", ok=False, http_status=404, checked_at=1000.0),
            self.probe(self.CDN + "F1", ok=False, http_status=404, checked_at=89400.0),
        ])
        row = self.link_row(link_id)
        self.assertEqual(row["state"], "dead")
        self.assertEqual(row["rank_score"], 0)

    def test_fold_two_404_same_day_hold(self):
        """Two failures on one UTC day are one bad afternoon, not proof."""
        links = self.film("Same Day Film", [self.CDN + "S1"])
        link_id = links[0]["id"]
        catalog_v2.apply_evidence(self.conn, [
            self.probe(self.CDN + "S1", ok=False, http_status=404, checked_at=1000.0),
            self.probe(self.CDN + "S1", ok=False, http_status=404, checked_at=2000.0),
        ])
        self.assertEqual(self.link_row(link_id)["state"], "unchecked")

    def test_fold_success_after_failure_revives(self):
        links = self.film("Revive Film", [self.CDN + "R1"])
        link_id = links[0]["id"]
        catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "R1", ok=False, http_status=404, checked_at=1000.0)])
        self.assertEqual(self.link_row(link_id)["state"], "unchecked")
        catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "R1", checked_at=2000.0)])
        self.assertEqual(self.link_row(link_id)["state"], "active")

    def test_fold_bare_client_rows_never_flip(self):
        """Two bare client reports, on separate days, still earn no verdict:
        only probe-shaped rows count toward the run."""
        links = self.film("Report Film", [self.CDN + "B1"])
        link_id = links[0]["id"]
        catalog_v2.apply_evidence(self.conn, [
            self.probe(self.CDN + "B1", ok=False, http_status=0,
                       error="Playback did not start", protocol="unusable",
                       checked_at=1000.0),
            self.probe(self.CDN + "B1", ok=False, http_status=0,
                       error="Playback did not start", protocol="unusable",
                       checked_at=89400.0),
        ])
        self.assertEqual(self.link_row(link_id)["state"], "unchecked")

    def test_evidence_journal_prune_matches_fold_order(self):
        """Prune-then-fold == fold-then-prune: the fold reads the whole
        journal either way, and the prune keeps the newest 50 rows."""
        def build(suffix, title):
            links = self.film(title, [self.CDN + suffix])
            link_id = links[0]["id"]
            for i in range(60):
                self.conn.execute(
                    "INSERT INTO cat_link_evidence(link_id, probed_at, ok,"
                    " latency_ms, error) VALUES(?, ?, 1, 100, NULL)",
                    (link_id, 1000.0 + i * 100000.0))
            self.conn.commit()
            return link_id

        def journal_count(link_id):
            return self.conn.execute(
                "SELECT COUNT(*) FROM cat_link_evidence WHERE link_id = ?",
                (link_id,)).fetchone()[0]

        # Fold-then-prune: one call folds all 60, then prunes to 50.
        link_a = build("P1", "Prune Film A")
        summary_a = catalog_v2.apply_evidence(self.conn, [], link_ids=[link_a])
        row_a = self.link_row(link_a)
        # Prune-then-fold: prune first, then fold the 50 survivors.
        link_b = build("P2", "Prune Film B")
        pruned_first = catalog_v2._prune_evidence_journal(self.conn, link_b)
        self.assertEqual(pruned_first, 10)
        summary_b = catalog_v2.apply_evidence(self.conn, [], link_ids=[link_b])
        row_b = self.link_row(link_b)
        self.assertEqual(summary_a["evidence_pruned"], 10)
        self.assertEqual(summary_b["evidence_pruned"], 0)
        self.assertEqual(journal_count(link_a), 50)
        self.assertEqual(journal_count(link_b), 50)
        for key in ("state", "latency_ms", "rank_score"):
            self.assertEqual(row_a[key], row_b[key],
                             "fold order must not change the link: %s" % key)

    def test_evidence_journal_prune_drops_rows_older_than_90_days(self):
        links = self.film("Old Film", [self.CDN + "O1"])
        link_id = links[0]["id"]
        for i in range(60):
            self.conn.execute(
                "INSERT INTO cat_link_evidence(link_id, probed_at, ok,"
                " latency_ms, error) VALUES(?, ?, 1, 100, NULL)",
                (link_id, i * 300000.0))
        self.conn.commit()
        summary = catalog_v2.apply_evidence(self.conn, [], link_ids=[link_id])
        count = self.conn.execute(
            "SELECT COUNT(*) FROM cat_link_evidence WHERE link_id = ?",
            (link_id,)).fetchone()[0]
        # Newest sample 17,700,000 s; 90 days behind it is 9,924,000 s, so
        # the 34 samples before it go and the 26 survivors stay.
        self.assertEqual(summary["evidence_pruned"], 34)
        self.assertEqual(count, 26)

    def test_client_timeout_report_without_http_evidence_moves_no_state(self):
        # One Piece S04E92, 2026-12-02: the app's "Playback did not start"
        # (60 s timeout, no HTTP status, no protocol) folded a live link
        # to dead. The report still moves timings, but it earns no state.
        links = self.film("Timeout Film", [self.CDN + "TO"])
        link_id = links[0]["id"]
        catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "TO", ok=False, http_status=0,
            error="Playback did not start", protocol="unusable",
            latency_ms=60197, speed=0.0, accepts_ranges=False,
            resumable=False, cors_open=False, checked_at=2000.0)])
        row = self.link_row(link_id)
        self.assertEqual(row["state"], "unchecked")
        self.assertEqual(row["latency_ms"], 60197)
        # ...and a later measured 404 still kills it: the guard excuses
        # the no-evidence sample, it does not immunise the link. 1-10: one
        # 404 only holds it; the second, on the next day, flips it dead.
        catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "TO", ok=False, http_status=404,
            checked_at=3000.0)])
        self.assertEqual(self.link_row(link_id)["state"], "unchecked")
        catalog_v2.apply_evidence(self.conn, [self.probe(
            self.CDN + "TO", ok=False, http_status=404,
            checked_at=89400.0)])
        self.assertEqual(self.link_row(link_id)["state"], "dead")

    # ---- idempotency -------------------------------------------------------- #
    def test_re_running_the_write_back_is_a_no_op(self):
        links = self.film("Steady Film", [self.CDN + "ST", self.CDN + "ST2"])
        catalog_v2.apply_evidence(self.conn, [
            self.probe(self.CDN + "ST", checked_at=1000.0),
            self.probe(self.CDN + "ST2", ok=False, http_status=410, latency_ms=0,
                       speed=0.0, accepts_ranges=False, resumable=False,
                       cors_open=False, checked_at=1000.0)])
        snapshot = [dict(row) for row in self.conn.execute(
            "SELECT * FROM cat_links ORDER BY id")]
        health, health_at, journal = (self.meta("health"), self.meta("health_at"),
                                      self.conn.execute(
                                          "SELECT COUNT(*) FROM cat_link_evidence").fetchone()[0])
        for _ in range(2):
            again = catalog_v2.apply_evidence(self.conn)
            self.assertEqual(again["links_updated"], 0)
            self.assertEqual(again["evidence_added"], 0)
            self.assertFalse(again["health_bumped"])
        self.assertEqual([dict(row) for row in self.conn.execute(
            "SELECT * FROM cat_links ORDER BY id")], snapshot)
        self.assertEqual(self.meta("health"), health)
        self.assertEqual(self.meta("health_at"), health_at)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_link_evidence").fetchone()[0], journal)

    def test_replaying_the_same_probe_does_not_double_the_journal(self):
        links = self.film("Replay Film", [self.CDN + "RP"])
        probe = self.probe(self.CDN + "RP", checked_at=1000.0)
        catalog_v2.apply_evidence(self.conn, [probe])
        second = catalog_v2.apply_evidence(self.conn, [probe])
        self.assertEqual(second["evidence_added"], 0)
        self.assertEqual(second["evidence_rows"], 1)
        self.assertEqual(second["links_updated"], 0)

    # ---- association -------------------------------------------------------- #
    def test_evidence_is_reattached_to_the_link_its_url_names(self):
        """A rebuild renumbers `cat_links`; the URL in the sample is the durable half."""
        links = self.film("Moved Film", [self.CDN + "M1", self.CDN + "M2"])
        right, wrong = links[0]["id"], links[1]["id"]
        self.conn.execute(
            "INSERT INTO cat_link_evidence (link_id, probed_at, ok, protocol, http_status,"
            " content_type, size_bytes, latency_ms, speed_mbps, accepts_ranges, error, url)"
            " VALUES (?, ?, 1, 'progressive', 200, 'video/mp4', 1200, 140, 6.5, 1, NULL, ?)",
            (wrong, 4000.0, self.CDN + "M1"))
        summary = catalog_v2.apply_evidence(self.conn)
        self.assertEqual(summary["evidence_repointed"], 1)
        healed = self.link_row(right)
        self.assertEqual((healed["state"], healed["latency_ms"], healed["last_evidence_at"]),
                         ("active", 140, 4000.0))
        untouched = self.link_row(wrong)
        self.assertEqual(untouched["state"], "unchecked")
        self.assertIsNone(untouched["last_evidence_at"])
        self.assertEqual(self.conn.execute(
            "SELECT link_id FROM cat_link_evidence WHERE url = ?",
            (self.CDN + "M1",)).fetchone()[0], right)

    def test_sample_of_an_unknown_url_is_reported_not_applied(self):
        links = self.film("Ghost Film", [self.CDN + "GHOST"])
        self.conn.execute(
            "INSERT INTO cat_link_evidence (link_id, probed_at, ok, protocol, latency_ms, url)"
            " VALUES (?, ?, 0, 'unusable', 0, 'https://gone.test/nothing')",
            (links[0]["id"], 5000.0))
        summary = catalog_v2.apply_evidence(self.conn)
        self.assertEqual(summary["evidence_orphaned"], 1)
        self.assertEqual(summary["links_updated"], 0)
        self.assertEqual(self.link_row(links[0]["id"])["state"], "unchecked")

    def test_link_ids_scope_and_limit_reach_every_link(self):
        links = self.film("Many Film", [self.CDN + str(i) for i in range(6)])
        probes = [self.probe(link["url"], checked_at=1000.0 + index)
                  for index, link in enumerate(links)]
        catalog_v2.apply_evidence(self.conn, probes)
        for index in (0, 3, 5):
            self.assertEqual(self.link_row(links[index]["id"])["state"], "active")
        only = catalog_v2.apply_evidence(self.conn, link_ids=[links[2]["id"]])
        self.assertEqual(only["links_scanned"], 1)
        limited = catalog_v2.apply_evidence(self.conn, limit=2)
        self.assertLessEqual(limited["links_scanned"], 2)

    def test_write_back_opens_no_socket_and_needs_no_ledger_helpers(self):
        links = self.film("Offline Film", [self.CDN + "OFF"])
        link_id = links[0]["id"]
        self.conn.execute(
            "INSERT INTO cat_link_evidence (link_id, probed_at, ok, protocol, http_status,"
            " latency_ms, speed_mbps, accepts_ranges) VALUES (?, ?, 1, 'progressive', 200,"
            " 80, 3.0, 1)", (link_id, 6000.0))

        def boom(*args, **kwargs):  # pragma: no cover - must never run
            raise AssertionError("apply_evidence() must not probe the network")

        with unittest.mock.patch.object(link_health, "probe", boom), \
                unittest.mock.patch.object(link_health, "probe_many", boom):
            summary = catalog_v2.apply_evidence(self.conn)
        self.assertEqual(summary["links_updated"], 1)
        self.assertEqual(self.link_row(link_id)["state"], "active")

    def test_works_on_a_projection_written_by_an_older_schema(self):
        """No `ledger_link_id`, no `url` on the journal, default tuple rows: still applies.

        Also pins the migration hazard: the extra column is added by its own ALTER
        and never indexed inside the DDL script that created the table.
        """
        conn = sqlite3.connect(":memory:")   # deliberately not sqlite3.Row
        try:
            conn.executescript("""
            CREATE TABLE cat_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT, release_id INTEGER NOT NULL,
                work_id INTEGER NOT NULL, url TEXT, final_url TEXT,
                kind TEXT, playability TEXT, state TEXT NOT NULL DEFAULT 'unchecked',
                resumable INTEGER NOT NULL DEFAULT 0, accepts_ranges INTEGER NOT NULL DEFAULT 0,
                cors_open INTEGER NOT NULL DEFAULT 0, ephemeral INTEGER NOT NULL DEFAULT 0,
                expires_at REAL, protocol TEXT, content_type TEXT, size_bytes INTEGER,
                latency_ms INTEGER, speed_mbps REAL, http_status INTEGER,
                last_evidence_at REAL, rank_score INTEGER NOT NULL DEFAULT 0,
                tier INTEGER NOT NULL DEFAULT 2);
            CREATE TABLE cat_link_evidence (
                id INTEGER PRIMARY KEY AUTOINCREMENT, link_id INTEGER NOT NULL,
                probed_at REAL NOT NULL, ok INTEGER NOT NULL, protocol TEXT,
                http_status INTEGER, content_type TEXT, size_bytes INTEGER,
                latency_ms INTEGER, speed_mbps REAL, accepts_ranges INTEGER, error TEXT);
            CREATE TABLE cat_projection_meta (key TEXT PRIMARY KEY, value TEXT);
            """)
            conn.execute("INSERT INTO cat_links (id, release_id, work_id, url, final_url,"
                         " kind, playability, rank_score, tier)"
                         " VALUES (7, 1, 1, 'https://cdn.test/old.mp4',"
                         " 'https://cdn.test/old.mp4', 'cdn_direct', 'stream', 750, 1)")
            conn.execute("INSERT INTO cat_link_evidence (link_id, probed_at, ok, protocol,"
                         " http_status, content_type, size_bytes, latency_ms, speed_mbps,"
                         " accepts_ranges) VALUES (7, 7000.0, 1, 'progressive', 206,"
                         " 'video/mp4', 4000, 60, 20.0, 1)")
            summary = catalog_v2.apply_evidence(conn, commit=True)
            self.assertEqual(summary["links_updated"], 1)
            row = conn.execute("SELECT state, rank_score, latency_ms, speed_mbps,"
                               " last_evidence_at, cors_open FROM cat_links"
                               " WHERE id = 7").fetchone()
            self.assertEqual(row[0], "active")
            # 300 stream + 150 download + 100 ranges + 0 CORS + 100 speed + 100 latency
            # + 100 tier1 = 850: the measured formula, minus the 80 we refuse to invent.
            self.assertEqual(row[1], 850)
            self.assertEqual((row[2], row[3], row[4]), (60, 20.0, 7000.0))
            self.assertEqual(row[5], 0)            # no CORS fact in the journal: not invented
            columns = {r[1] for r in conn.execute("PRAGMA table_info(cat_link_evidence)")}
            self.assertIn("url", columns)          # migrated in, and not indexed
            health = conn.execute("SELECT value FROM cat_projection_meta"
                                  " WHERE key = 'health'").fetchone()[0]
            self.assertEqual(health, "1")
            # a CORS fact from a live probe is the only thing that lifts it further
            conn.execute("INSERT INTO cat_links (id, release_id, work_id, url, final_url,"
                         " kind, playability, rank_score, tier)"
                         " VALUES (8, 1, 1, 'https://cdn.test/cors.mp4',"
                         " 'https://cdn.test/cors.mp4', 'cdn_direct', 'stream', 750, 1)")
            catalog_v2.apply_evidence(conn, [link_health.ProbeResult(
                url="https://cdn.test/cors.mp4", ok=True, protocol="progressive",
                http_status=206, content_type="video/mp4", size_bytes=4000,
                streamable=True, downloadable=True, accepts_ranges=True, resumable=True,
                cors_open=True, latency_ms=60, download_speed_mbps=20.0, checked_at=7000.0)])
            self.assertEqual(conn.execute(
                "SELECT rank_score, cors_open FROM cat_links WHERE id = 8").fetchone(),
                (930, 1))                          # score_link's documented practical ceiling
        finally:
            conn.close()

    def test_needs_a_projected_database(self):
        conn = sqlite3.connect(":memory:")
        try:
            with self.assertRaises(ValueError):
                catalog_v2.apply_evidence(conn)
        finally:
            conn.close()

    # ---- adult and provenance posture -------------------------------------- #
    def test_adult_links_are_healed_like_any_other_and_no_provenance_leaks(self):
        adult = self.film("Adult Title", [self.CDN + "ADT"], is_18_plus=1)
        public = self.film("Public Title", [self.CDN + "PUB"])
        link_ids = [adult[0]["id"], public[0]["id"]]
        summary = catalog_v2.apply_evidence(self.conn, [
            self.probe(self.CDN + "ADT", checked_at=1000.0),
            self.probe(self.CDN + "PUB", checked_at=1000.0)])
        for link_id in link_ids:
            self.assertEqual(self.link_row(link_id)["state"], "active")
        # the flag and the row are untouched: measurement changes state, never visibility
        self.assertEqual(self.conn.execute(
            "SELECT is_18_plus FROM cat_works WHERE title = 'Adult Title'").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM cat_links").fetchone()[0], 2)
        text = json.dumps(summary, sort_keys=True)
        for leak in ("site-a", "google_cdn", "a.test", "video-downloads", "source_site",
                     "service", "url", "final_url", "Adult"):
            self.assertNotIn(leak, text)


class RevisionVectorTests(ProjectionTestCase):
    """§16.2: four monotonic version groups, each moved only by its own writer."""

    CDN = "https://video-downloads.googleusercontent.com/"

    def src(self, url):
        return {"source_name": "g", "service": "google_cdn", "resource_id": "x",
                "source_url": url, "final_url": url, "playback_type": "direct",
                "is_temporary": 0, "status": "active"}

    def batch_series(self, title="Sync Beats"):
        self.add_post("site-a", f"https://a.test/{title.casefold().replace(' ', '-')}/",
                      clean_title=title, year=2020, content_type="series", releases=[
                          {"release_title": f"{title} S01E1-E2", "season": "1",
                           "episode": "1-2", "quality": "720p",
                           "sources": [self.src(self.CDN + title.replace(' ', '-'))]}])
        self.project()
        return self.works(title, 2020)[0]

    def test_projection_versions_has_every_key_zero_before_any_projection(self):
        versions = catalog_v2.projection_versions(self.conn)
        self.assertEqual(set(versions), set(catalog_v2.REVISION_KEYS))
        self.assertEqual(versions, {"catalog_rev": 0, "health_rev": 0,
                                    "offsets_rev": 0, "entitlements_rev": 0})

    def test_unchanged_rebuild_bumps_catalog_rev_and_nothing_else(self):
        self.batch_series()
        first = catalog_v2.projection_versions(self.conn)
        self.assertEqual(first["catalog_rev"], 1)
        summary = catalog_v2.project(self.conn, rev=1, verbose=False)
        second = catalog_v2.projection_versions(self.conn)
        self.assertEqual(second["catalog_rev"], first["catalog_rev"] + 1)
        self.assertEqual(summary["catalog_rev"], second["catalog_rev"])
        for key in ("health_rev", "offsets_rev", "entitlements_rev"):
            self.assertEqual(second[key], first[key])

    def test_offset_report_bumps_offsets_rev_and_nothing_else(self):
        work = self.batch_series("Offset Beats")
        before = catalog_v2.projection_versions(self.conn)
        catalog_v2.record_offset(self.conn, work_key=work["work_key"], season_number=1,
                                 episode_number=1, offset_seconds=800)
        after = catalog_v2.projection_versions(self.conn)
        self.assertEqual(after["offsets_rev"], before["offsets_rev"] + 1)
        for key in ("catalog_rev", "health_rev", "entitlements_rev"):
            self.assertEqual(after[key], before[key])

    def test_entitlement_edit_bumps_entitlements_rev_and_nothing_else(self):
        work = self.batch_series("Paid Beats")
        before = catalog_v2.projection_versions(self.conn)
        catalog_v2.set_entitlement(self.conn, work_key=work["work_key"],
                                   model="rental", price_minor=1500)
        after = catalog_v2.projection_versions(self.conn)
        self.assertEqual(after["entitlements_rev"], before["entitlements_rev"] + 1)
        for key in ("catalog_rev", "health_rev", "offsets_rev"):
            self.assertEqual(after[key], before[key])

    def test_evidence_apply_bumps_health_rev_and_nothing_else(self):
        work = self.batch_series("Measured Beats")
        link = self.conn.execute(
            "SELECT id, url FROM cat_links WHERE work_id = ?", (work["id"],)).fetchone()
        before = catalog_v2.projection_versions(self.conn)
        probe = link_health.ProbeResult(url=link["url"], ok=True, protocol="progressive",
                                        http_status=206, content_type="video/mp4",
                                        size_bytes=500000000, latency_ms=80,
                                        download_speed_mbps=9.0, accepts_ranges=True,
                                        resumable=True, cors_open=True, checked_at=1000.0)
        catalog_v2.apply_evidence(self.conn, [probe])
        after = catalog_v2.projection_versions(self.conn)
        self.assertEqual(after["health_rev"], 1)
        for key in ("catalog_rev", "offsets_rev", "entitlements_rev"):
            self.assertEqual(after[key], before[key])


class IdMapTests(ProjectionTestCase):
    """§3/A2: ids still churn on rebuild, but every renumbering is journalled."""

    CDN = "https://video-downloads.googleusercontent.com/"

    def src(self, tag):
        return {"source_name": "g", "service": "google_cdn", "resource_id": tag,
                "source_url": f"{self.CDN}{tag}", "final_url": f"{self.CDN}{tag}",
                "playback_type": "direct", "is_temporary": 0, "status": "active"}

    def test_rebuild_journals_renumbered_release_and_link_ids(self):
        self.add_post("site-a", "https://a.test/first-film/", clean_title="First Film",
                      year=2020, releases=[
                          {"release_title": "First Film 1080p", "quality": "1080p",
                           "sources": [self.src("F1")]}])
        self.add_post("site-a", "https://a.test/second-film/", clean_title="Second Film",
                      year=2021, releases=[
                          {"release_title": "Second Film 1080p", "quality": "1080p",
                           "sources": [self.src("S1")]}])
        self.project()
        old_release = self.conn.execute(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = 'Second Film'").fetchone()[0]
        old_link = self.conn.execute(
            "SELECT l.id FROM cat_links l JOIN cat_releases r ON r.id = l.release_id"
            " JOIN cat_works w ON w.id = r.work_id WHERE w.title = 'Second Film'").fetchone()[0]
        # a second print on the FIRST work shifts every later row's id by one
        self.add_post("site-b", "https://b.test/first-film-4k/", clean_title="First Film",
                      year=2020, releases=[
                          {"release_title": "First Film 4K", "quality": "2160p",
                           "sources": [self.src("F2")]}])
        summary = catalog_v2.project(self.conn, rev=2, verbose=False)
        new_release = self.conn.execute(
            "SELECT r.id FROM cat_releases r JOIN cat_works w ON w.id = r.work_id"
            " WHERE w.title = 'Second Film'").fetchone()[0]
        new_link = self.conn.execute(
            "SELECT l.id FROM cat_links l JOIN cat_releases r ON r.id = l.release_id"
            " JOIN cat_works w ON w.id = r.work_id WHERE w.title = 'Second Film'").fetchone()[0]
        self.assertNotEqual(old_release, new_release)
        self.assertNotEqual(old_link, new_link)
        for kind, old, new in (("release", old_release, new_release),
                               ("link", old_link, new_link)):
            row = _row(self.conn,
                       "SELECT * FROM cat_id_map WHERE kind = ? AND old_id = ?", kind, old)
            self.assertIsNotNone(row, f"{kind} id churn not journalled")
            self.assertEqual(row["new_id"], new)
            self.assertEqual(row["rev"], summary["catalog_rev"])
        # works kept their order — nothing journalled that did not move
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_id_map WHERE kind = 'work'").fetchone()[0], 0)
        self.assertEqual(summary["id_mapped"], 2)


class SeasonPackExpansionTests(ProjectionTestCase):
    """A3/G-2: a pack is enumerable exactly when the ledger says how long it is."""

    CDN = "https://video-downloads.googleusercontent.com/"

    def src(self, tag):
        return {"source_name": "g", "service": "google_cdn", "resource_id": tag,
                "source_url": f"{self.CDN}{tag}", "final_url": f"{self.CDN}{tag}",
                "playback_type": "direct", "is_temporary": 0, "status": "active"}

    def pack_post(self, title, label, extra_releases=(), tag="PACK"):
        releases = [{"release_title": label, "season": "1", "episode": "Batch",
                     "quality": "720p", "sources": [self.src(tag)]}]
        releases += list(extra_releases)
        self.add_post("site-a", f"https://a.test/{title.casefold().replace(' ', '-')}/",
                      clean_title=title, year=2021, content_type="series",
                      releases=releases)

    def test_pack_with_episode_count_hint_becomes_enumerable(self):
        self.pack_post("Harbor Lights", "Harbor Lights S01 Complete 12EP 720p")
        summary = self.project()
        work = self.works("Harbor Lights", 2021)[0]
        numbers = [e["number"] for e in self.conn.execute(
            "SELECT number FROM cat_episodes WHERE work_id = ? ORDER BY number",
            (work["id"],)).fetchall()]
        self.assertEqual(numbers, list(range(1, 13)))
        self.assertEqual(summary["episodes"], 12)
        rel = self.releases(work["id"])[0]
        self.assertEqual(rel["coverage_type"], "season_pack")
        linked = self.conn.execute(
            "SELECT COUNT(*) FROM cat_release_episodes WHERE release_id = ?",
            (rel["id"],)).fetchone()[0]
        self.assertEqual(linked, 12)
        # the pack is a streamable covering print, so it can be the best print
        best = self.conn.execute(
            "SELECT COUNT(*) FROM cat_episodes WHERE work_id = ? AND best_release_id = ?",
            (work["id"], rel["id"])).fetchone()[0]
        self.assertEqual(best, 12)

    def test_pack_without_any_span_data_stays_empty_and_queued(self):
        self.pack_post("Silent Waters", "Silent Waters S01 Complete 720p")
        self.project()
        work = self.works("Silent Waters", 2021)[0]
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_episodes WHERE work_id = ?",
            (work["id"],)).fetchone()[0], 0, "an unknowable span must not be invented")
        row = _row(self.conn,
                   "SELECT * FROM cat_review_queue WHERE kind = 'season_pack_span_unresolved'")
        self.assertIsNotNone(row)
        self.assertEqual(row["work_id"], work["id"])
        self.assertIsNotNone(row["release_id"], "the queue row must name the pack print")

    def test_pack_expands_only_beyond_the_episodes_already_projected(self):
        episodes = [{"release_title": f"Grid Runners S01E{n}", "season": "1",
                     "episode": str(n), "quality": "720p",
                     "sources": [self.src(f"GR{n}")]} for n in (1, 2, 3)]
        self.pack_post("Grid Runners", "Grid Runners S01 Complete 12EP 720p",
                       extra_releases=episodes, tag="GRP")
        self.project()
        work = self.works("Grid Runners", 2021)[0]
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_episodes WHERE work_id = ?",
            (work["id"],)).fetchone()[0], 12)
        pack = self.conn.execute(
            "SELECT id FROM cat_releases WHERE work_id = ? AND coverage_type = 'season_pack'",
            (work["id"],)).fetchone()[0]
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_release_episodes WHERE release_id = ?",
            (pack,)).fetchone()[0], 12)
        covering = self.conn.execute(
            """
            SELECT COUNT(DISTINCT re.release_id) FROM cat_release_episodes re
            JOIN cat_episodes e ON e.id = re.episode_id
            WHERE e.work_id = ? AND e.number = 1
            """, (work["id"],)).fetchone()[0]
        self.assertEqual(covering, 2, "episode 1 must be covered by its own print AND the pack")


class RepackTieBreakTests(ProjectionTestCase):
    """A7/§5.2: on a quality tie the fresher print wins — print_version DESC, id DESC."""

    CDN = "https://video-downloads.googleusercontent.com/"

    def src(self, tag):
        return {"source_name": "g", "service": "google_cdn", "resource_id": tag,
                "source_url": f"{self.CDN}{tag}", "final_url": f"{self.CDN}{tag}",
                "playback_type": "direct", "is_temporary": 0, "status": "active"}

    def test_equal_quality_newer_print_wins_best_release(self):
        self.add_post("site-a", "https://a.test/tide-line/", clean_title="Tide Line",
                      year=2022, content_type="series", releases=[
                          {"release_title": "Tide Line S01E01 720p WEB-DL x264 v1",
                           "season": "S01", "episode": "01", "quality": "720p",
                           "codec": "x264", "sources": [self.src("TIDE-V1")]},
                          {"release_title": "Tide Line S01E01 720p WEB-DL x264 v2",
                           "season": "S01", "episode": "01", "quality": "720p",
                           "codec": "x264", "sources": [self.src("TIDE-V2")]},
                      ])
        self.project()
        work = self.works("Tide Line", 2022)[0]
        first, second = self.releases(work["id"])
        self.assertEqual(first["quality_score"], second["quality_score"],
                         "fixture lost its tie — scores must be equal to prove the rule")
        self.assertGreater(second["print_version"], first["print_version"])
        episode = _row(self.conn, "SELECT * FROM cat_episodes WHERE work_id = ?", work["id"])
        self.assertEqual(episode["best_release_id"], second["id"],
                         "the older v1 print won the tie (id ASC is reverted behaviour)")

    def test_full_print_tie_prefers_the_later_id_at_work_and_episode_level(self):
        self.add_post("site-a", "https://a.test/parity-line/", clean_title="Parity Line",
                      year=2022, content_type="series", releases=[
                          {"release_title": "Parity Line S01E01 720p WEBRip x265",
                           "season": "S01", "episode": "01", "quality": "720p",
                           "codec": "x265", "size": "800MB",
                           "sources": [self.src("PAR-A")]},
                          {"release_title": "Parity Line S01E01 480p BluRay x265 ESubs",
                           "season": "S01", "episode": "01", "quality": "480p",
                           "codec": "x265", "size": "800MB",
                           "sources": [self.src("PAR-B")]},
                      ])
        self.project()
        work = self.works("Parity Line", 2022)[0]
        first, second = self.releases(work["id"])
        self.assertEqual(first["quality_score"], second["quality_score"])
        self.assertEqual(first["print_version"], second["print_version"])
        self.assertLess(first["id"], second["id"])
        episode = _row(self.conn, "SELECT * FROM cat_episodes WHERE work_id = ?", work["id"])
        self.assertEqual(episode["best_release_id"], second["id"],
                         "episode tie did not go id DESC")
        self.assertEqual(work["max_resolution"], second["resolution"],
                         "work max_resolution did not agree with the episode tiebreak")


class OffsetMajorityTests(ProjectionTestCase):
    """A8/§4.3: offsets publish by vote, so one wrong report cannot move playback."""

    def series(self, title="Late Beats"):
        self.add_post("site-a", f"https://a.test/{title.casefold().replace(' ', '-')}/",
                      clean_title=title, year=2021, content_type="series", releases=[
                          {"release_title": f"{title} S01E1-E2", "season": "1",
                           "episode": "1-2", "quality": "720p"}])
        self.project()
        return self.works(title, 2021)[0]["work_key"]

    def report(self, key, seconds):
        return catalog_v2.record_offset(self.conn, work_key=key, season_number=1,
                                        episode_number=1, offset_seconds=seconds)

    def published(self, key):
        return _row(self.conn,
                    "SELECT * FROM cat_offsets WHERE work_key = ?", key)

    def test_quorate_offset_survives_a_single_wrong_report(self):
        key = self.series("Quorum Beats")
        for _ in range(3):
            result = self.report(key, 900)
        self.assertEqual(result["confirmed_by"], 3)
        self.assertEqual(result["quorum"], catalog_v2.OFFSET_QUORUM)
        wrong = self.report(key, -200)
        self.assertEqual(wrong["offset_seconds"], 900,
                         "one dissent outvoted a quorate offset")
        row = self.published(key)
        self.assertEqual(row["offset_seconds"], 900)

    def test_strict_majority_flips_the_published_offset(self):
        key = self.flip_setup = self.series("Flip Beats")
        for _ in range(3):
            self.report(key, 900)
        for _ in range(3):
            self.assertEqual(self.report(key, -200)["offset_seconds"], 900)
        flipped = self.report(key, -200)
        self.assertEqual(flipped["offset_seconds"], -200, "4-3 majority did not flip")
        self.assertEqual(self.published(key)["offset_seconds"], -200)

    def test_equal_votes_keep_the_incumbent_instead_of_the_last_writer(self):
        key = self.series("Steady Beats")
        self.report(key, 900)
        tied = self.report(key, -200)
        self.assertEqual(tied["offset_seconds"], 900, "a 1-1 tie followed the last writer")
        self.report(key, 900)
        self.assertEqual(self.published(key)["offset_seconds"], 900)

    def test_legacy_confirmations_are_seeded_into_the_vote_ledger(self):
        key = self.series("Legacy Beats")
        self.conn.execute(
            "INSERT INTO cat_offsets (work_key, season_number, episode_number,"
            " release_label, offset_seconds, confirmed_by, updated_at)"
            " VALUES (?, 1, 1, '', 900, 3, ?)", (key, time.time()))
        self.conn.commit()
        result = self.report(key, -200)
        self.assertEqual(result["offset_seconds"], 900,
                         "pre-majority confirmations were not seeded as votes")

    def test_confirmation_only_report_does_not_bump_offsets_rev(self):
        key = self.series("Quiet Beats")
        self.report(key, 900)
        rev = catalog_v2.projection_versions(self.conn)["offsets_rev"]
        self.report(key, 900)
        self.assertEqual(catalog_v2.projection_versions(self.conn)["offsets_rev"], rev)


class ReviewQueueTests(ProjectionTestCase):
    """A9/S13: year and external-id conflicts queue for a human; resolutions stick."""

    CDN = "https://video-downloads.googleusercontent.com/"

    def src(self, tag):
        return {"source_name": "g", "service": "google_cdn", "resource_id": tag,
                "source_url": f"{self.CDN}{tag}", "final_url": f"{self.CDN}{tag}",
                "playback_type": "direct", "is_temporary": 0, "status": "active"}

    def test_close_years_without_external_ids_are_queued_as_year_conflict(self):
        self.add_post("site-a", "https://a.test/echo-falls-2023/",
                      clean_title="Echo Falls", year=2023)
        self.add_post("site-b", "https://b.test/echo-falls-2025/",
                      clean_title="Echo Falls", year=2025)
        self.project()
        rows = self.conn.execute(
            "SELECT * FROM cat_review_queue WHERE kind = 'year_conflict'").fetchall()
        self.assertEqual(len(rows), 2, "both sides of the conflict must be queued")
        for work in self.conn.execute(
                "SELECT * FROM cat_works WHERE title = 'Echo Falls'").fetchall():
            self.assertEqual(work["identity_suspect"], 1)

    def test_distant_years_are_not_a_year_conflict(self):
        self.add_post("site-a", "https://a.test/far-apart-2011/",
                      clean_title="Far Apart", year=2011)
        self.add_post("site-b", "https://b.test/far-apart-2024/",
                      clean_title="Far Apart", year=2024)
        self.project()
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_review_queue WHERE kind = 'year_conflict'"
            " AND detail LIKE '%Far Apart%'").fetchone()[0], 0)

    def test_merged_alias_sharing_no_words_raises_external_id_conflict(self):
        self.add_post("site-a", "https://a.test/quantum-heist/",
                      clean_title="Quantum Heist", year=2023, imdb_id="tt9990001",
                      releases=[{"release_title": "Quantum Heist 1080p", "quality": "1080p"}])
        self.add_post("site-b", "https://b.test/desi-detective/",
                      clean_title="Desi Detective", year=2023, imdb_id="tt9990001",
                      releases=[{"release_title": "Desi Detective 1080p", "quality": "1080p"}])
        self.project()
        self.assertEqual(len(self.works("Quantum Heist", 2023)), 1)
        row = _row(self.conn,
                   "SELECT * FROM cat_review_queue WHERE kind = 'external_id_conflict'")
        self.assertIsNotNone(row, "an imdb merge with zero shared words must be reviewed")

    def test_ordinary_alias_does_not_raise_external_id_conflict(self):
        self.add_post("site-a", "https://a.test/quantum-heist/",
                      clean_title="Quantum Heist", year=2023, imdb_id="tt9990002",
                      releases=[{"release_title": "Quantum Heist 1080p", "quality": "1080p"}])
        self.add_post("site-b", "https://b.test/quantum-heist-hindi/",
                      clean_title="Quantum Heist", year=2023, imdb_id="tt9990002",
                      releases=[{"release_title": "Quantum Heist Hindi 1080p",
                                 "quality": "1080p"}])
        self.project()
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_review_queue WHERE kind = 'external_id_conflict'"
        ).fetchone()[0], 0)

    def test_suspect_print_is_excluded_until_a_cli_resolution_restores_it(self):
        self.add_post("site-a", "https://a.test/mystery-drops/",
                      clean_title="Mystery Drops", year=2022, content_type="series",
                      releases=[{"release_title": "Mystery Drops E02 720p", "season": "",
                                 "episode": "2", "quality": "720p",
                                 "sources": [self.src("MYST-E2")]}])
        self.project()
        work = self.works("Mystery Drops", 2022)[0]
        rel = self.releases(work["id"])[0]
        self.assertEqual(rel["identity_suspect"], 1)
        episode = _row(self.conn, "SELECT * FROM cat_episodes WHERE work_id = ?", work["id"])
        self.assertIsNone(episode["best_release_id"],
                          "an unresolved suspect print must not serve anyone")
        queue = _row(self.conn,
                     "SELECT * FROM cat_review_queue WHERE kind = 'season_unresolved'"
                     " AND release_id = ?", rel["id"])
        self.assertIsNotNone(queue)
        with __import__("contextlib").redirect_stdout(__import__("io").StringIO()):
            catalog_v2.main([str(self.db_path), "--resolve-review", str(queue["id"])])
        self.assertIsNotNone(self.conn.execute(
            "SELECT resolved_at FROM cat_review_queue WHERE id = ?",
            (queue["id"],)).fetchone()[0])
        episode = _row(self.conn, "SELECT * FROM cat_episodes WHERE work_id = ?", work["id"])
        self.assertEqual(episode["best_release_id"], rel["id"],
                         "resolving the review must let the print win its episode back")
        # the decision sticks through a full rebuild — no re-suspecting, no re-queueing
        catalog_v2.project(self.conn, rev=2, verbose=False)
        rel = self.releases(work["id"])[0]
        self.assertEqual(rel["identity_suspect"], 0)
        queue = _row(self.conn,
                     "SELECT * FROM cat_review_queue WHERE kind = 'season_unresolved'"
                     " AND release_id = ?", rel["id"])
        self.assertIsNotNone(queue["resolved_at"],
                             "a resolved review re-opened itself on rebuild")
        episode = _row(self.conn, "SELECT * FROM cat_episodes WHERE work_id = ?", work["id"])
        self.assertEqual(episode["best_release_id"], rel["id"])


class UnpopulatedColumnsTests(ProjectionTestCase):
    """A11/§4.2: episode/season/work columns carry exactly what the ledger says."""

    def series(self, title, releases, year=2020):
        self.add_post("site-a", f"https://a.test/{title.casefold().replace(' ', '-')}/",
                      clean_title=title, year=year, content_type="series",
                      releases=releases)
        self.project()
        return self.works(title, year)[0]

    def test_label_named_episode_facts_are_populated(self):
        work = self.series("Campus Beats", [
            {"release_title": "Campus Beats S01E02 Midterm Blues 2020-05-10 45min 1080p WEB-DL",
             "season": "S01", "episode": "02", "quality": "1080p"}])
        episode = _row(self.conn, "SELECT * FROM cat_episodes WHERE work_id = ?", work["id"])
        self.assertEqual(episode["title"], "Midterm Blues")
        self.assertEqual(episode["air_date"], "2020-05-10")
        self.assertEqual(episode["runtime_minutes"], 45)

    def test_bare_label_leaves_the_columns_null(self):
        work = self.series("Quiet Beats", [
            {"release_title": "Quiet Beats S01E01 720p", "season": "1",
             "episode": "1", "quality": "720p"}])
        episode = _row(self.conn, "SELECT * FROM cat_episodes WHERE work_id = ?", work["id"])
        self.assertIsNone(episode["title"])
        self.assertIsNone(episode["air_date"])
        self.assertIsNone(episode["runtime_minutes"])

    def test_season_title_is_taken_from_the_label_that_names_one(self):
        work = self.series("Exam Beats", [
            {"release_title": "Exam Beats Season 2: Exams 720p", "season": "2",
             "episode": "Batch", "quality": "720p"}])
        season = _row(self.conn, "SELECT * FROM cat_seasons WHERE work_id = ? AND number = 2",
                      work["id"])
        self.assertEqual(season["title"], "Exams")

    def test_s00_print_is_a_special_season_not_an_unresolved_zero(self):
        work = self.series("Holiday Beats", [
            {"release_title": "Holiday Beats S00E01 Holiday Special 720p",
             "season": "S00", "episode": "1", "quality": "720p"}])
        season = _row(self.conn, "SELECT * FROM cat_seasons WHERE work_id = ? AND number = 0",
                      work["id"])
        self.assertEqual(season["season_type"], "special")
        rel = self.releases(work["id"])[0]
        self.assertEqual(rel["identity_suspect"], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_review_queue WHERE kind = 'season_unresolved'"
        ).fetchone()[0], 0)

    def test_work_runtime_only_when_a_label_states_it(self):
        self.add_post("site-a", "https://a.test/long-says-film/",
                      clean_title="Long Says Film", year=2019, releases=[
                          {"release_title": "Long Says Film 1080p 120min WEB-DL",
                           "quality": "1080p"}])
        self.add_post("site-a", "https://a.test/quiet-film/",
                      clean_title="Quiet Film", year=2019, releases=[
                          {"release_title": "Quiet Film 1080p WEB-DL", "quality": "1080p"}])
        self.project()
        self.assertEqual(self.works("Long Says Film", 2019)[0]["runtime_minutes"], 120)
        self.assertIsNone(self.works("Quiet Film", 2019)[0]["runtime_minutes"],
                          "runtime nobody stated must stay NULL, not be invented")


class PartsTests(ProjectionTestCase):
    """A4/S4: cat_parts exists only where one work really splits into parts."""

    def film(self, title, labels, year=2024):
        self.add_post("site-a", f"https://a.test/{title.casefold().replace(' ', '-')}/",
                      clean_title=title, year=year, releases=[
                          {"release_title": label, "quality": "1080p"}
                          for label in labels])
        self.project()
        return self.works(title, year)[0]

    def test_parts_and_chapters_materialize_and_link_their_prints(self):
        work = self.film("Dusk Saga", ["Dusk Saga Part 1 1080p",
                                       "Dusk Saga Chapter 2 1080p",
                                       "Dusk Saga Disc 3 1080p"])
        parts = self.conn.execute(
            "SELECT number, title FROM cat_parts WHERE work_id = ? ORDER BY number",
            (work["id"],)).fetchall()
        self.assertEqual([p["number"] for p in parts], [1, 2, 3])
        self.assertTrue(all(p["title"] for p in parts))
        by_label = {r["label"]: r["part_number"] for r in self.releases(work["id"])}
        self.assertEqual(by_label["Dusk Saga Part 1 1080p"], 1)
        self.assertEqual(by_label["Dusk Saga Chapter 2 1080p"], 2)
        self.assertEqual(by_label["Dusk Saga Disc 3 1080p"], 3)

    def test_a_single_part_label_does_not_fabricate_structure(self):
        work = self.film("Lone Part Film", ["Lone Part Film Part 2 1080p"])
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM cat_parts WHERE work_id = ?",
            (work["id"],)).fetchone()[0], 0)


class EntitlementTests(ProjectionTestCase):
    """A12/§11.2: paid offers are writable, survive rebuilds, and order by priority."""

    def film(self, title="Vault Film", year=2023, label=None):
        self.add_post("site-a", f"https://a.test/{title.casefold().replace(' ', '-')}/",
                      clean_title=title, year=year, releases=[
                          {"release_title": label or f"{title} 1080p WEB-DL",
                           "quality": "1080p"}])
        self.project()
        return self.works(title, year)[0]

    def offers(self, work_id):
        return self.conn.execute(
            "SELECT * FROM cat_entitlements WHERE work_id = ? ORDER BY display_priority",
            (work_id,)).fetchall()

    def test_display_priority_matches_the_documented_ladder(self):
        self.assertEqual(
            [catalog_v2.derive_display_priority(m) for m in
             ("free", "ads", "flatrate", "rental", "purchase")],
            [10, 20, 30, 40, 50])

    def test_work_level_paid_offer_replaces_the_free_default(self):
        work = self.film("Flatrate Film")
        result = catalog_v2.set_entitlement(self.conn, work_key=work["work_key"],
                                            model="flatrate", price_minor=4900,
                                            currency="INR")
        self.assertTrue(result["applied"])
        rows = self.offers(work["id"])
        self.assertEqual([r["model"] for r in rows], ["flatrate"])
        self.assertEqual(rows[0]["display_priority"], 30)
        self.assertEqual(rows[0]["price_minor"], 4900)
        self.assertEqual(self.works("Flatrate Film", 2023)[0]["entitlement_model"], "flatrate")

    def test_unknown_model_is_refused(self):
        work = self.film("Guarded Film")
        with self.assertRaises(ValueError):
            catalog_v2.set_entitlement(self.conn, work_key=work["work_key"], model="barter")

    def test_offer_survives_a_full_rebuild(self):
        work = self.film("Rented Film")
        catalog_v2.set_entitlement(self.conn, work_key=work["work_key"], model="rental",
                                   price_minor=1900, rental_hours=48, ownership="timered")
        catalog_v2.project(self.conn, rev=2, verbose=False)
        rows = self.offers(work["id"])
        self.assertEqual([r["model"] for r in rows], ["rental"])
        self.assertEqual(rows[0]["rental_hours"], 48)
        self.assertEqual(rows[0]["display_priority"], 40)

    def test_per_print_offer_sits_alongside_the_work_default(self):
        work = self.film("Dual Offer Film", label="Dual Offer Film 4K HDR")
        catalog_v2.set_entitlement(self.conn, work_key=work["work_key"], model="purchase",
                                   release_label="Dual Offer Film 4K HDR", price_minor=9900)
        rows = self.offers(work["id"])
        models = sorted(r["model"] for r in rows)
        self.assertEqual(models, ["free", "purchase"])
        purchase = next(r for r in rows if r["model"] == "purchase")
        self.assertIsNotNone(purchase["release_id"])
        self.assertEqual(purchase["display_priority"], 50)

    def test_rule_for_an_unprojected_print_is_applied_by_the_next_projection(self):
        work = self.film("Future Print Film")
        result = catalog_v2.set_entitlement(self.conn, work_key=work["work_key"],
                                            model="ads", release_label="Future Print Film 2160p")
        self.assertFalse(result["applied"])
        self.add_post("site-b", "https://b.test/future-print-film-uhd/",
                      clean_title="Future Print Film", year=2023, releases=[
                          {"release_title": "Future Print Film 2160p", "quality": "2160p"}])
        catalog_v2.project(self.conn, rev=2, verbose=False)
        rows = self.offers(self.works("Future Print Film", 2023)[0]["id"])
        self.assertIn("ads", [r["model"] for r in rows])
        ads = next(r for r in rows if r["model"] == "ads")
        self.assertIsNotNone(ads["release_id"])

    def test_cli_writes_an_entitlement(self):
        import contextlib
        import io
        work = self.film("Cli Priced Film")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            catalog_v2.main([str(self.db_path), "--set-entitlement", work["work_key"],
                             "--model", "rental", "--price", "1500",
                             "--rental-hours", "24"])
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["model"], "rental")
        rows = self.offers(work["id"])
        self.assertEqual([r["model"] for r in rows], ["rental"])
        self.assertEqual(rows[0]["rental_hours"], 24)
        self.assertEqual(rows[0]["requires_account"], 0)


class NeedleSnapshotProjectionTests(ProjectionTestCase):
    """The projection builds the needle snapshot (Session 147) so the next
    process start reads ~1,300 rows instead of two DISTINCT scans over
    download_sources (~12.8s on the live catalog)."""

    def test_projection_builds_the_needle_snapshot(self):
        self.add_post("vegamovies", "https://vega.test/snapshot-film/",
                      clean_title="Snapshot Film", year=2024,
                      releases=[{"release_title": "Snapshot Film 1080p",
                                 "quality": "1080p",
                                 "sources": [{"source_name": "Zzsnapshotprobe Mirror",
                                              "service": "zzsnapshotprobe",
                                              "resource_id": "x",
                                              "source_url": "https://zz.test/f/1",
                                              "final_url": "https://zz.test/f/1",
                                              "playback_type": "direct",
                                              "is_temporary": 0,
                                              "status": "active"}]}])
        self.project()
        stored = {r[0] for r in
                  self.conn.execute("SELECT value FROM site_needle_values")}
        self.assertIn("zzsnapshotprobe", stored)
        stamp = self.conn.execute(
            "SELECT value FROM cat_projection_meta "
            "WHERE key = 'needle_snapshot_at'").fetchone()
        projected = self.conn.execute(
            "SELECT value FROM cat_projection_meta "
            "WHERE key = 'projected_at'").fetchone()
        self.assertIsNotNone(stamp)
        self.assertEqual(stamp[0], projected[0])
        # And the serve path reads it: the next _ensure_schema serves the
        # snapshot instead of scanning the ledger.
        self.assertIn("zzsnapshotprobe", redact.site_needles(str(self.db_path)))


class AnalyzeProjectionTests(ProjectionTestCase):
    """The projection runs ANALYZE after the bulk load (Session 153), so the
    planner's stats reflect the tables it just rebuilt."""

    def test_projection_writes_planner_stats(self):
        self.add_post("vegamovies", "https://vega.test/analyze-film/",
                      clean_title="Analyze Film", year=2024,
                      releases=[{"release_title": "Analyze Film 1080p",
                                 "quality": "1080p",
                                 "sources": [{"source_name": "Analyze Mirror",
                                              "service": "analyzesvc",
                                              "resource_id": "x",
                                              "source_url": "https://an.test/f/1",
                                              "final_url": "https://an.test/f/1",
                                              "playback_type": "direct",
                                              "is_temporary": 0,
                                              "status": "active"}]}])
        self.project()
        rows = self.conn.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()[0]
        self.assertGreater(rows, 0)


class LanguageBridgeProjectionTests(ProjectionTestCase):
    """The projection builds the language bridge (Session 151) so a Hindi
    browse reads one indexed EXISTS instead of a correlated scan over 1.7M
    `cat_releases` rows (113s cold / 4-6s warm on the live catalog)."""

    def test_projection_builds_the_language_bridge(self):
        self.add_post("vegamovies", "https://vega.test/bridge-film/",
                      clean_title="Bridge Film", year=2024,
                      releases=[{"release_title": "Bridge Film 1080p",
                                 "quality": "1080p",
                                 "sources": [{"source_name": "Bridge Mirror",
                                             "service": "bridgesvc",
                                             "resource_id": "x",
                                             "source_url": "https://br.test/f/1",
                                             "final_url": "https://br.test/f/1",
                                             "playback_type": "direct",
                                             "is_temporary": 0,
                                             "status": "active"}]}])
        self.project()
        work_id = self.conn.execute(
            "SELECT id FROM cat_works WHERE title LIKE 'Bridge Film%'").fetchone()[0]
        rows = {r[1] for r in self.conn.execute(
            "SELECT work_id, language FROM cat_work_languages WHERE work_id = ?",
            (work_id,))}
        self.assertIn("hindi", rows)
        stamp = self.conn.execute(
            "SELECT value FROM cat_projection_meta "
            "WHERE key = 'language_bridge_at'").fetchone()
        projected = self.conn.execute(
            "SELECT value FROM cat_projection_meta "
            "WHERE key = 'projected_at'").fetchone()
        self.assertIsNotNone(stamp)
        self.assertEqual(stamp[0], projected[0])
        # A second projection rebuilds, it does not duplicate: the PK holds.
        before = self.conn.execute(
            "SELECT COUNT(*) FROM cat_work_languages").fetchone()[0]
        self.project()
        after = self.conn.execute(
            "SELECT COUNT(*) FROM cat_work_languages").fetchone()[0]
        self.assertEqual(after, before)


class WorkDetailLadderTests(ProjectionTestCase):
    """2-button Phase 2: the detail answer serves the merged ladder per scope."""

    @staticmethod
    def _cdn(tag):
        return {"source_name": "CDN", "service": "google_cdn", "resource_id": tag,
                "source_url": f"https://video-downloads.googleusercontent.com/{tag}",
                "final_url": f"https://video-downloads.googleusercontent.com/{tag}",
                "playback_type": "direct", "is_temporary": 0, "status": "active"}

    def _twin_movie(self, *, clean_title="Twin Film", year=2024):
        self.add_post("hdhub4u", "https://hdhub4u.test/twin-film/",
                      clean_title=clean_title, year=year, releases=[
            {"release_title": f"{clean_title} 1080p WEB-DL", "quality": "1080p",
             "sources": [self._cdn("twin-1080p")]},
            {"release_title": f"{clean_title} 720p", "quality": "720p",
             "sources": [self._cdn("twin-720p")]},
        ])
        self.project()
        work = self.works(clean_title, year)[0]
        return catalog_api.work_detail(self.conn, work_id=work["id"])

    def test_movie_detail_merges_two_prints_into_one_ladder(self):
        detail = self._twin_movie()
        ladder = detail["quality_ladder"]
        self.assertEqual(detail["option_groups"], ladder,
                         "option_groups is the v1 name for the same ladder")
        self.assertEqual(len(ladder), 1, "a movie is one whole-work scope")
        group = ladder[0]
        self.assertIsNone(group["season"])
        self.assertIsNone(group["episode"])
        self.assertEqual([t["band"] for t in group["tiers"]],
                         ["1080p", "720p"])
        self.assertEqual(group["auto"]["band"], "1080p",
                         "best playable band is the auto pick")
        for tier in group["tiers"]:
            self.assertFalse(tier["gated"])
            self.assertEqual(tier["alternates_count"], 0,
                             "one copy per print, no alternates")
            self.assertEqual(tier["backup_handles"], [])
            self.assertTrue(tier["download_url"].startswith(
                "/api/v1/download?id="), tier)
        self.assertEqual(detail["work"]["best_quality"], "1080p")

    def test_series_detail_ladders_are_per_episode_scope(self):
        self.add_post("hdhub4u", "https://hdhub4u.test/twin-beats/",
                      clean_title="Twin Beats", year=2024, content_type="series",
                      releases=[
            {"release_title": "Twin Beats S01E01-E02 1080p", "quality": "1080p",
             "season": "1", "episode": "01-02", "sources": [self._cdn("beats-1080p")]},
            {"release_title": "Twin Beats S01E01-E02 720p", "quality": "720p",
             "season": "1", "episode": "01-02", "sources": [self._cdn("beats-720p")]},
            {"release_title": "Twin Beats S01E03-E04 720p", "quality": "720p",
             "season": "1", "episode": "03-04", "sources": [self._cdn("beats-720p-2")]},
        ])
        self.project()
        work = self.works("Twin Beats", 2024)[0]
        detail = catalog_api.work_detail(self.conn, work_id=work["id"])
        ladder = detail["quality_ladder"]
        self.assertEqual(len(ladder), 2,
                         "a range print never lends its band to another episode")
        self.assertEqual(ladder[0]["season"], 1)
        self.assertEqual(ladder[0]["episode"], "range:1-2")
        self.assertEqual([t["band"] for t in ladder[0]["tiers"]],
                         ["1080p", "720p"])
        self.assertEqual(ladder[1]["episode"], "range:3-4")
        self.assertEqual([t["band"] for t in ladder[1]["tiers"]], ["720p"])

    def test_gated_bands_mark_tiers_without_hiding_them(self):
        self._twin_movie()
        work = self.works("Twin Film", 2024)[0]
        detail = catalog_api.work_detail(
            self.conn, work_id=work["id"], gated_bands=("1080p",))
        group = detail["quality_ladder"][0]
        self.assertEqual([t["band"] for t in group["tiers"]],
                         ["720p", "1080p"], "free tiers sort before gated ones")
        self.assertFalse(group["tiers"][0]["gated"])
        self.assertTrue(group["tiers"][1]["gated"])
        self.assertEqual(group["auto"]["band"], "720p",
                         "auto is the best PLAYABLE (non-gated) tier")
        self.assertEqual(detail["work"]["best_quality"], "1080p",
                         "best_quality is derived, not gated")

    def test_best_quality_derives_from_max_resolution(self):
        self.add_post("hdhub4u", "https://hdhub4u.test/small-film/",
                      clean_title="Small Film", year=2024, releases=[
            {"release_title": "Small Film 480p", "quality": "480p",
             "sources": [self._cdn("small-480p")]},
        ])
        self.project()
        work = self.works("Small Film", 2024)[0]
        detail = catalog_api.work_detail(self.conn, work_id=work["id"])
        self.assertEqual(detail["work"]["best_quality"], "480p")
        self.assertEqual(
            [t["band"] for t in detail["quality_ladder"][0]["tiers"]],
            ["480p"])


class ResetFalseUpsertTests(ProjectionTestCase):
    """Phase 2 item 6: project(reset=False) must upsert, not crash.

    Before this fix the second run died ~2 min in on the plain INSERT into
    cat_works (UNIQUE constraint failed: cat_works.work_key), and the prints
    below it would have duplicated (cat_releases has no UNIQUE key) or gone
    stale (cat_links INSERT OR IGNORE). Each test projects once with the
    default reset=True, then again with reset=False, and asserts the second
    run is a refresh: same ids, same counts, changed fields updated.
    """

    CDN = "https://video-downloads.googleusercontent.com/"

    def src(self, tag):
        return {"source_name": "g", "service": "google_cdn", "resource_id": tag,
                "source_url": f"{self.CDN}{tag}", "final_url": f"{self.CDN}{tag}",
                "playback_type": "direct", "is_temporary": 0, "status": "active"}

    def _ids(self, table, order="id"):
        return [int(r[0]) for r in self.conn.execute(
            f"SELECT id FROM {table} ORDER BY {order}").fetchall()]

    def _count(self, table):
        return int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def test_repeat_projection_with_reset_false_is_stable(self):
        self.add_post("hdhub4u", "https://hdhub4u.test/example-film/",
                      clean_title="Example Film", year=2024, releases=[
                          {"release_title": "Example Film 1080p WEB-DL", "quality": "1080p",
                           "sources": [self.src("ex-1080")]},
                          {"release_title": "Example Film 480p", "quality": "480p",
                           "sources": [self.src("ex-480")]},
                      ])
        first = self.project()
        works, releases, links = (self._ids("cat_works"), self._ids("cat_releases"),
                                  self._ids("cat_links"))
        self.assertEqual(len(works), 1)
        self.assertEqual(len(releases), 2)
        self.assertEqual(len(links), 2)
        second = self.project(reset=False)
        self.assertEqual(self._ids("cat_works"), works, "work ids must be stable")
        self.assertEqual(self._ids("cat_releases"), releases, "print ids must be stable")
        self.assertEqual(self._ids("cat_links"), links, "link ids must be stable")
        self.assertEqual(second["works"], first["works"])
        self.assertEqual(second["releases"], 0, "no new prints on a repeat run")
        self.assertEqual(second["release_dups"], first["releases"],
                         "every print is a reuse on the second run")
        self.assertEqual(self._count("cat_works"), 1)
        self.assertEqual(self._count("cat_releases"), 2)
        self.assertEqual(self._count("cat_links"), 2)

    def test_reset_false_refreshes_changed_fields_and_keeps_probe_state(self):
        post_id = self.add_post("hdhub4u", "https://hdhub4u.test/refresh-film/",
                                clean_title="Refresh Film", year=2024, releases=[
                                    {"release_title": "Refresh Film 1080p", "quality": "1080p",
                                     "languages": '["Hindi"]',
                                     "sources": [self.src("rf-1080")]},
                                ])
        self.project()
        work = self.works("Refresh Film", 2024)[0]
        link = self.conn.execute("SELECT * FROM cat_links WHERE work_id = ?",
                                 (work["id"],)).fetchone()
        # The ledger changes: a new poster + rating on the post, a new audio
        # language on the print, a new final URL on the source.
        self.conn.execute("UPDATE posts SET poster_url = ?, imdb_rating = ? WHERE id = ?",
                          ("https://cdn/poster-v2.jpg", 8.5, post_id))
        self.conn.execute("UPDATE releases SET languages = ? WHERE post_id = ?",
                          ('["Hindi", "English"]', post_id))
        self.conn.execute("UPDATE download_sources SET final_url = ? WHERE source_url = ?",
                          (f"{self.CDN}rf-1080-v2", link["url"]))
        # …while the probe pipeline has marked the link dead: that verdict is
        # owned by apply_evidence(), not the projection, and must survive.
        self.conn.execute("UPDATE cat_links SET state = 'dead' WHERE id = ?", (link["id"],))
        self.conn.commit()
        self.project(reset=False)
        refreshed = self.works("Refresh Film", 2024)[0]
        self.assertEqual(len(self.works("Refresh Film", 2024)), 1, "no duplicate work")
        self.assertEqual(refreshed["id"], work["id"], "work id must be stable")
        # Carry-over: metadata columns are fill-only-empty on conflict, so a
        # stored poster/rating is kept and never upgraded by a later post
        # value (the old assertions here pinned the overwrite behaviour).
        self.assertEqual(refreshed["poster_url"], "https://cdn/poster.jpg",
                         "fill-only-empty keeps the first poster")
        self.assertEqual(refreshed["imdb_rating"], 7.5,
                         "fill-only-empty keeps the first rating")
        self.assertEqual(self._count("cat_releases"), 1, "no duplicate print")
        release = self.releases(work["id"])[0]
        self.assertIn("English", release["audio_languages"],
                      "print descriptor columns refresh on reuse")
        self.assertEqual(self._count("cat_links"), 1, "no duplicate link")
        same_link = self.conn.execute(
            "SELECT * FROM cat_links WHERE id = ?", (link["id"],)).fetchone()
        self.assertEqual(same_link["final_url"], f"{self.CDN}rf-1080-v2",
                         "ledger-owned link columns refresh")
        self.assertEqual(same_link["state"], "dead",
                         "probe-owned link state must survive a re-projection")

    def test_reset_false_series_episodes_and_reviews_do_not_duplicate(self):
        self.add_post("site-a", "https://a.test/mystery-drops/",
                      clean_title="Mystery Drops", year=2022, content_type="series",
                      releases=[
                          {"release_title": "Mystery Drops S01E01 720p", "season": "1",
                           "episode": "1", "quality": "720p", "sources": [self.src("MYST-E1")]},
                          {"release_title": "Mystery Drops S01E02 720p", "season": "1",
                           "episode": "2", "quality": "720p", "sources": [self.src("MYST-E2")]},
                          {"release_title": "Mystery Drops E02 720p", "season": "",
                           "episode": "2", "quality": "720p", "sources": [self.src("MYST-E2B")]},
                      ])
        self.project()
        episodes = self._ids("cat_episodes")
        queue = self._count("cat_review_queue")
        # S01E01 + S01E02 + the season-less print's own (season 0, episode 2) row.
        self.assertEqual(len(episodes), 3)
        self.assertEqual(queue, 1, "the season-less print raises exactly one review")
        self.project(reset=False)
        self.assertEqual(self._ids("cat_episodes"), episodes, "episode ids must be stable")
        self.assertEqual(self._count("cat_episodes"), 3, "no duplicate episodes")
        self.assertEqual(self._count("cat_review_queue"), queue,
                         "reviews must not re-raise on a repeat run")
        # Season 1 from the episode prints + season 0 from the suspect print.
        self.assertEqual(self._count("cat_seasons"), 2, "no duplicate season")


class SharedPosterGuardTests(ProjectionTestCase):
    """FLAG 2 / T5: the projection must never stamp one poster URL onto
    many works. Live shape (2026-11-29): the Masterplan backdrop on 8,558
    works, a second backdrop on 6,673, a site logo on 4,526 — because the
    projector took the first post's poster unconditionally."""

    # The Masterplan backdrop shared by 8,558 live works.
    BAD_POSTER = ("https://image.tmdb.org/t/p/original/"
                  "7ULXMNvmZSi13zN3EZjz8wbER9B.jpg")
    GOOD_POSTER = "https://image.tmdb.org/t/p/w500/good-poster.jpg"
    LOGO_POSTER = ("https://7starhd.rich/wp-content/uploads/2025/08/"
                   "7starhd-logo.png")

    def test_shared_poster_is_not_stamped_on_works(self):
        for n in range(11):
            self.add_post(f"site-{n}", f"https://site-{n}.example/film-{n}/",
                          clean_title=f"Shared Film {n}", year=2000 + n,
                          poster_url=self.BAD_POSTER)
        self.project()
        for n in range(11):
            rows = self.works(f"Shared Film {n}", 2000 + n)
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]["poster_url"],
                              "a poster shared by 11 works is a bad import, "
                              "not art — the work ships with no poster")

    def test_shared_poster_reattaches_from_the_works_own_pages(self):
        # Ingest merges same-title+year pages into one posts row (fuzzy
        # title+year match), so the work's second page is inserted directly
        # — matching the production ledger, where cross-key twins are
        # separate rows (e.g. `suzume-2022` vs `suzume_2022`) and the
        # projection groups them by title+year.
        self.add_post("site-a", "https://a.example/guarded/",
                      clean_title="Guarded Film", year=2024,
                      poster_url=self.BAD_POSTER)
        self.conn.execute(
            "INSERT INTO posts (url, slug, title, clean_title, year,"
            " content_type, seasons, poster_url, backdrop_urls, imdb_rating,"
            " genres, synopsis, is_18_plus, is_animated, source_site,"
            " industry, country, language, canonical_key, tmdb_id, imdb_id)"
            " VALUES ('https://b.example/guarded/', 'guarded',"
            " 'Guarded Film (2024)', 'Guarded Film', 2024, 'movie', NULL,"
            " ?, NULL, 7.5, '[\"Action\"]', 'Guarded Film synopsis', 0, 0,"
            " 'site-b', 'Bollywood', 'India', 'Hindi',"
            " 'guarded_film_2024', NULL, NULL)",
            (self.GOOD_POSTER,))
        self.conn.commit()
        for n in range(10):
            self.add_post(f"site-{n}", f"https://site-{n}.example/film-{n}/",
                          clean_title=f"Filler Film {n}", year=2000 + n,
                          poster_url=self.BAD_POSTER)
        self.project()
        rows = self.works("Guarded Film", 2024)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["poster_url"], self.GOOD_POSTER)
        for n in range(10):
            filler = self.works(f"Filler Film {n}", 2000 + n)
            self.assertEqual(len(filler), 1)
            self.assertIsNone(filler[0]["poster_url"])

    def test_site_logo_never_becomes_a_work_poster(self):
        self.add_post("site-a", "https://a.example/logo-film/",
                      clean_title="Logo Film", year=2024,
                      poster_url=self.LOGO_POSTER)
        self.project()
        rows = self.works("Logo Film", 2024)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["poster_url"])

    def test_a_poster_on_a_few_works_is_left_alone(self):
        for n in range(3):
            self.add_post(f"site-{n}", f"https://site-{n}.example/film-{n}/",
                          clean_title=f"Small Film {n}", year=2000 + n,
                          poster_url=self.GOOD_POSTER)
        self.project()
        for n in range(3):
            rows = self.works(f"Small Film {n}", 2000 + n)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["poster_url"], self.GOOD_POSTER)

    def test_tmdb_repaired_poster_survives_a_rebuild(self):
        """T5-TMDb-fallback transience: a repair that came from TMDb (no
        usable own-page alternate) used to revert to NULL at the next
        rebuild, because the projection re-votes from the posts only and
        the guard has no TMDb fallback. The repair writes the TMDb poster
        back to the work's earliest post, so the rebuild re-votes it."""
        tmdb_poster = "https://image.tmdb.org/t/p/w500/fixed-poster.jpg"
        self.add_post("site-a", "https://a.example/tmdb-film/",
                      clean_title="Tmdb Film", year=2024, tmdb_id=123,
                      imdb_id="tt0000001", poster_url=self.BAD_POSTER)
        for n in range(10):
            self.add_post(f"site-{n}", f"https://site-{n}.example/film-{n}/",
                          clean_title=f"Filler Film {n}", year=2000 + n,
                          poster_url=self.BAD_POSTER)
        self.project()
        # Live pre-T5 state: the bad stamp still sits on cat_works (the
        # fresh projection above only cleared it in memory of this run).
        # Re-stamp it, repair with the TMDb fallback, then rebuild.
        self.conn.execute(
            "UPDATE cat_works SET poster_url = ?", (self.BAD_POSTER,))
        self.conn.commit()
        counters = poster_guard.repair_shared_posters(
            self.conn, dry_run=False,
            tmdb_resolver=lambda tid, iid: tmdb_poster if tid == 123 else None)
        self.assertEqual(counters["fixed_from_tmdb"], 1)
        self.assertEqual(counters["written_back_to_posts"], 1)
        self.project()
        rows = self.works("Tmdb Film", 2024)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["poster_url"], tmdb_poster)
        for n in range(10):
            filler = self.works(f"Filler Film {n}", 2000 + n)
            self.assertEqual(len(filler), 1)
            self.assertIsNone(filler[0]["poster_url"])

# ------------------------------------------------------------------ #
# Penguin S1 phantom-episode repair (2026-11-30, work 4179).
#
# These tests live here — not in their own module — because a new
# Fast_Fetch/test_*.py must be promoted to a CI step (or EXCLUDED: in
# backend-ci.yml) and this lane was barred from touching
# .github/workflows/*. The landing lane may promote them to
# test_repair_penguin_episodes.py + one backend-ci.yml step; until then
# they run under this module's step. The fixture mirrors the live
# Penguin rows measured read-only 2026-11-30 (work 4179, seasons
# 4999/5000, episode ids 30089-30198, the six season-0-only releases
# 194861/194978-194982), with a reduced link set: 3 season packs + 2
# episode-range prints over S1 1..108, one single_episode print per
# E01..E08, and the 6 S0-only releases. Counts are asserted from the
# fixture itself, never from the live totals.
# ------------------------------------------------------------------ #


SCHEMA = """
CREATE TABLE cat_works (id INTEGER PRIMARY KEY, work_key TEXT UNIQUE NOT NULL,
  title TEXT NOT NULL, year INTEGER, work_type TEXT NOT NULL DEFAULT 'unknown',
  episode_count INTEGER NOT NULL DEFAULT 0, imdb_id TEXT, tmdb_id INTEGER);
CREATE TABLE cat_seasons (id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL,
  number INTEGER NOT NULL, season_type TEXT NOT NULL DEFAULT 'regular',
  title TEXT, episode_count INTEGER NOT NULL DEFAULT 0,
  UNIQUE (work_id, number, season_type));
CREATE TABLE cat_episodes (id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL,
  season_id INTEGER NOT NULL, number INTEGER NOT NULL,
  absolute_number INTEGER, title TEXT, air_date TEXT, runtime_minutes INTEGER,
  best_release_id INTEGER, UNIQUE (season_id, number));
CREATE TABLE cat_releases (id INTEGER PRIMARY KEY, work_id INTEGER NOT NULL,
  season_number INTEGER, label TEXT, source_site TEXT,
  coverage_type TEXT NOT NULL DEFAULT 'whole_work', episode_range TEXT,
  quality_score INTEGER NOT NULL DEFAULT 0, print_version INTEGER NOT NULL DEFAULT 0,
  streamable_count INTEGER NOT NULL DEFAULT 0, identity_suspect INTEGER NOT NULL DEFAULT 0);
CREATE TABLE cat_release_episodes (release_id INTEGER NOT NULL,
  episode_id INTEGER NOT NULL, ordinal INTEGER NOT NULL,
  PRIMARY KEY (release_id, episode_id));
"""


def build_fixture(path):
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO cat_works (id, work_key, title, year, work_type,"
        " episode_count, imdb_id, tmdb_id) VALUES"
        " (4179, 'imdb:tt15435876', 'The Penguin', 2024, 'series', 110,"
        " 'tt15435876', 194764)")
    conn.execute(
        "INSERT INTO cat_seasons (id, work_id, number, episode_count)"
        " VALUES (4999, 4179, 1, 108), (5000, 4179, 0, 2)")
    # Live id layout: S1 1..8 -> 30089..30096, S0 1 -> 30097,
    # S1 9..108 -> 30098..30197, S0 5 -> 30198.
    ep_ids = {}
    for n in range(1, 109):
        eid = 30088 + n if n <= 8 else 30089 + n
        title = None
        if n == 1:
            title = "Server"
        elif 2 <= n <= 5:
            title = "Filesforever Mirror"
        elif n in (6, 7):
            title = "Server"
        elif n == 8:
            title = "Filesforever Mirror"
        conn.execute(
            "INSERT INTO cat_episodes (id, work_id, season_id, number,"
            " absolute_number, title, best_release_id)"
            " VALUES (?, 4179, 4999, ?, ?, ?, 194969)",
            (eid, n, n + 2, title))
        ep_ids[n] = eid
    for eid, n, absolute in ((30097, 1, 1), (30198, 5, 2)):
        conn.execute(
            "INSERT INTO cat_episodes (id, work_id, season_id, number,"
            " absolute_number, title, best_release_id)"
            " VALUES (?, 4179, 5000, ?, ?, NULL, NULL)", (eid, n, absolute))
        ep_ids[("s0", n)] = eid
    # 3 season packs + 2 episode-range prints over all of S1 1..108.
    rel = 194900
    for cov in ("season_pack", "season_pack", "season_pack",
                "episode_range", "episode_range"):
        rel += 1
        conn.execute(
            "INSERT INTO cat_releases (id, work_id, season_number, label,"
            " source_site, coverage_type, quality_score, streamable_count)"
            " VALUES (?, 4179, 1, ?, 'katmoviehd', ?, 605, 1)",
            (rel, f"pack {rel}", cov))
        for n in range(1, 109):
            conn.execute(
                "INSERT INTO cat_release_episodes VALUES (?, ?, ?)",
                (rel, ep_ids[n], n))
    # One single_episode print per real episode; best quality wins.
    for n in range(1, 9):
        rid = 194800 + n
        conn.execute(
            "INSERT INTO cat_releases (id, work_id, season_number, label,"
            " source_site, coverage_type, quality_score, streamable_count)"
            " VALUES (?, 4179, 1, ?, 'multimovies', 'single_episode', 700, 1)",
            (rid, f"The Penguin S01E0{n} Server"))
        conn.execute("INSERT INTO cat_release_episodes VALUES (?, ?, ?)",
                     (rid, ep_ids[n], n))
    # The vegamovies season pack every junk row points at.
    conn.execute(
        "INSERT INTO cat_releases (id, work_id, season_number, label,"
        " source_site, coverage_type, quality_score, streamable_count)"
        " VALUES (194969, 4179, 1, 'The Penguin Season 1 Zip Pack',"
        " 'vegamovies', 'season_pack', 605, 1)")
    # The six season-0-only releases.
    for rid, ep in ((194861, ("s0", 1)), (194978, ("s0", 1)),
                    (194979, ("s0", 5)), (194980, ("s0", 1)),
                    (194981, ("s0", 5)), (194982, ("s0", 1))):
        conn.execute(
            "INSERT INTO cat_releases (id, work_id, season_number, label,"
            " source_site, coverage_type, quality_score, streamable_count)"
            " VALUES (?, 4179, NULL, ?, 'ssrmovies', 'single_episode', 500, 0)",
            (rid, f"s0-only {rid}"))
        conn.execute("INSERT INTO cat_release_episodes VALUES (?, ?, ?)",
                     (rid, ep_ids[ep], ep[1]))
    conn.commit()
    return conn



class PosterEpisodeData3413Tests(ProjectionTestCase):
    """2026-12-11 defects: (1) /api/v1/posts served the Masterplan
    backdrop as poster_url for unrelated titles because the v1 path read
    posts.poster_url with no shared-poster guard (12,106 canonical keys
    carry it in posts; cat_works holds none); (2) Peaky Blinders showed
    a 480-episode season — the resolution-as-range misread ("1-108" off
    "1080p") was parser-fixed 2026-11-30, but incremental projection
    never reconciled the stored derivation, so phantom prints/episodes
    survived every re-projection."""

    BAD_POSTER = SharedPosterGuardTests.BAD_POSTER
    GOOD_POSTER = SharedPosterGuardTests.GOOD_POSTER

    def test_v1_posts_suppresses_shared_poster_keeps_own(self):
        for n in range(11):
            self.add_post(f"site-{n}", f"https://site-{n}.example/film-{n}/",
                          clean_title=f"Shared Film {n}", year=2000 + n,
                          poster_url=self.BAD_POSTER)
        self.add_post("site-good", "https://good.example/own-film/",
                      clean_title="Own Film", year=2024,
                      poster_url=self.GOOD_POSTER)
        self.conn.commit()
        shared = viewer.api_v1_get_posts(query="Shared Film 3", limit=5)
        self.assertTrue(shared["results"])
        for item in shared["results"]:
            self.assertNotEqual(item.get("poster_url"), self.BAD_POSTER,
                                "a poster shared by 11 works must not ship "
                                "as this work's poster on /api/v1/posts")
        own = viewer.api_v1_get_posts(query="Own Film", limit=5)
        self.assertEqual(own["results"][0].get("poster_url"),
                         self.GOOD_POSTER,
                         "the work's own poster still ships")

    def test_reset_false_replaces_stored_shared_poster(self):
        for n in range(11):
            self.add_post(f"site-{n}", f"https://site-{n}.example/film-{n}/",
                          clean_title=f"Shared Film {n}", year=2000 + n,
                          poster_url=self.BAD_POSTER)
        self.project()
        # Simulate the pre-guard stamp surviving in cat_works.
        self.conn.execute("UPDATE cat_works SET poster_url = ?",
                          (self.BAD_POSTER,))
        self.conn.commit()
        self.project(reset=False)
        for n in range(11):
            rows = self.works(f"Shared Film {n}", 2000 + n)
            self.assertIsNone(rows[0]["poster_url"],
                              "fill-only-empty must not keep a stored "
                              "shared poster forever")

    def _series_with_phantom_range(self, duplicate=False):
        self.add_post("site-a", "https://a.example/phantom-show/",
                      clean_title="Phantom Show", year=2022,
                      content_type="series",
                      releases=[{
                          "release_title": "Phantom Show S01 Episode 01 - 1080p 10bit",
                          "season": "1", "episode": "1", "quality": "1080p",
                          "sources": [{"source_name": "g",
                                       "service": "google_cdn",
                                       "resource_id": "PH-E1",
                                       "source_url": "https://video-downloads.googleusercontent.com/PH-E1",
                                       "final_url": "https://video-downloads.googleusercontent.com/PH-E1",
                                       "playback_type": "direct",
                                       "is_temporary": 0, "status": "active"}]}])
        self.project()
        work = self.works("Phantom Show", 2022)[0]
        release = self.releases(work["id"])[0]
        self.assertEqual(release["coverage_type"], "single_episode")
        season_id = self.conn.execute(
            "SELECT id FROM cat_seasons WHERE work_id = ? AND number = 1",
            (work["id"],)).fetchone()[0]
        if duplicate:
            cur = self.conn.execute(
                "INSERT INTO cat_releases (work_id, season_number, label,"
                " source_site, origin_url, coverage_type, episode_range,"
                " resolution, source_tag, codec, size_bytes, created_at)"
                " SELECT work_id, season_number, label, source_site,"
                " origin_url, 'episode_range', '1-108', resolution,"
                " source_tag, codec, size_bytes, created_at"
                " FROM cat_releases WHERE id = ?", (release["id"],))
            phantom_id = cur.lastrowid
        else:
            phantom_id = release["id"]
            self.conn.execute(
                "UPDATE cat_releases SET coverage_type = 'episode_range',"
                " episode_range = '1-108' WHERE id = ?", (phantom_id,))
        for number in range(2, 109):
            cur = self.conn.execute(
                "INSERT INTO cat_episodes (work_id, season_id, number)"
                " VALUES (?, ?, ?)", (work["id"], season_id, number))
            self.conn.execute(
                "INSERT INTO cat_release_episodes"
                " (release_id, episode_id, ordinal) VALUES (?, ?, ?)",
                (phantom_id, cur.lastrowid, number))
        ep1 = self.conn.execute(
            "SELECT id FROM cat_episodes WHERE season_id = ? AND number = 1",
            (season_id,)).fetchone()[0]
        self.conn.execute(
            "INSERT OR IGNORE INTO cat_release_episodes"
            " (release_id, episode_id, ordinal) VALUES (?, ?, 1)",
            (phantom_id, ep1))
        self.conn.commit()
        return work, release

    def _episode_numbers(self, work_id):
        return [int(r[0]) for r in self.conn.execute(
            "SELECT number FROM cat_episodes WHERE work_id = ?"
            " ORDER BY number", (work_id,))]

    def test_reset_false_reconciles_phantom_range_print(self):
        work, release = self._series_with_phantom_range()
        self.assertEqual(len(self._episode_numbers(work["id"])), 108)
        summary = self.project(reset=False)
        rows = self.releases(work["id"])
        self.assertEqual(len(rows), 1, "same print reclaimed, no duplicate")
        self.assertEqual(rows[0]["id"], release["id"])
        self.assertEqual(rows[0]["coverage_type"], "single_episode")
        self.assertEqual(rows[0]["episode_range"], "")
        self.assertEqual(self._episode_numbers(work["id"]), [1],
                         "phantom episodes 2..108 pruned")
        self.assertEqual(summary["episodes_pruned"], 107)

    def test_reset_false_prunes_duplicate_phantom_print(self):
        work, release = self._series_with_phantom_range(duplicate=True)
        self.assertEqual(len(self.releases(work["id"])), 2)
        summary = self.project(reset=False)
        rows = self.releases(work["id"])
        self.assertEqual(len(rows), 1, "phantom duplicate deleted")
        self.assertEqual(rows[0]["id"], release["id"])
        self.assertEqual(self._episode_numbers(work["id"]), [1])
        self.assertEqual(summary["stale_prints_pruned"], 1)
        self.assertEqual(summary["episodes_pruned"], 107)

    def _series_with_pack(self, title, per_episode_count, pack_label):
        """A series with `per_episode_count` single-episode prints + 1 pack."""
        def src(tag):
            return {"source_name": "g", "service": "google_cdn",
                    "resource_id": tag,
                    "source_url": f"https://video-downloads.googleusercontent.com/{tag}",
                    "final_url": f"https://video-downloads.googleusercontent.com/{tag}",
                    "playback_type": "direct", "is_temporary": 0,
                    "status": "active"}
        releases = [{
            "release_title": f"{title} S01E{n:02d} 720p", "season": "1",
            "episode": str(n), "quality": "720p",
            "sources": [src(f"{title[:2].upper()}-E{n}")],
        } for n in range(1, per_episode_count + 1)]
        releases.append({
            "release_title": pack_label, "season": "1", "episode": "Batch",
            "quality": "720p", "sources": [src(f"{title[:2].upper()}-PACK")]})
        self.add_post("site-a",
                      f"https://a.example/{title.casefold().replace(' ', '-')}/",
                      clean_title=title, year=2022, content_type="series",
                      releases=releases)
        self.project()
        work = self.works(title, 2022)[0]
        pack = self.conn.execute(
            "SELECT id FROM cat_releases WHERE work_id = ?"
            " AND coverage_type = 'season_pack'", (work["id"],)).fetchone()
        self.assertIsNotNone(pack, "fixture must project a season_pack print")
        return work, int(pack[0])

    def _pack_link_count(self, pack_id):
        return self.conn.execute(
            "SELECT COUNT(*) FROM cat_release_episodes WHERE release_id = ?",
            (pack_id,)).fetchone()[0]

    def test_pack_linked_phantom_episodes_pruned_to_proven_span(self):
        # Peaky Blinders S1 shape: per-episode prints prove 6, an
        # empty-range pack is linked to all 108 phantom episodes.
        work, pack_id = self._series_with_pack(
            "Pack Phantom Show", 6, "Pack Phantom Show S01 Complete 720p")
        season_id = self.conn.execute(
            "SELECT id FROM cat_seasons WHERE work_id = ? AND number = 1",
            (work["id"],)).fetchone()[0]
        for number in range(7, 109):
            cur = self.conn.execute(
                "INSERT INTO cat_episodes (work_id, season_id, number)"
                " VALUES (?, ?, ?)", (work["id"], season_id, number))
            self.conn.execute(
                "INSERT INTO cat_release_episodes"
                " (release_id, episode_id, ordinal) VALUES (?, ?, ?)",
                (pack_id, cur.lastrowid, number))
        self.conn.commit()
        self.assertEqual(len(self._episode_numbers(work["id"])), 108)
        self.assertEqual(self._pack_link_count(pack_id), 108)
        summary = self.project(reset=False)
        self.assertEqual(self._episode_numbers(work["id"]),
                         [1, 2, 3, 4, 5, 6],
                         "pack links must not keep phantom episodes alive")
        self.assertEqual(self._pack_link_count(pack_id), 6,
                         "pack links pruned to the proven span")
        self.assertEqual(summary["pack_phantom_links_pruned"], 102)
        self.assertEqual(summary["episodes_pruned"], 102)

    def test_legit_pack_covering_real_episodes_unchanged(self):
        work, pack_id = self._series_with_pack(
            "Harbor Pack Show", 24, "Harbor Pack Show S01 Complete 24EP 720p")
        self.assertEqual(len(self._episode_numbers(work["id"])), 24)
        summary = self.project(reset=False)
        self.assertEqual(self._episode_numbers(work["id"]),
                         list(range(1, 25)))
        self.assertEqual(self._pack_link_count(pack_id), 24)
        self.assertEqual(summary["pack_phantom_links_pruned"], 0)
        self.assertEqual(summary["episodes_pruned"], 0)

    def test_legit_long_season_with_pack_unchanged(self):
        work, pack_id = self._series_with_pack(
            "Long Runner Show", 120, "Long Runner Show S01 Complete 720p")
        self.assertEqual(len(self._episode_numbers(work["id"])), 120)
        summary = self.project(reset=False)
        self.assertEqual(len(self._episode_numbers(work["id"])), 120)
        self.assertEqual(self._pack_link_count(pack_id), 120)
        self.assertEqual(summary["pack_phantom_links_pruned"], 0)
        self.assertEqual(summary["episodes_pruned"], 0)

    def test_pack_only_108_hint_season_unchanged(self):
        # A pack whose own label claims 108 episodes, with no per-episode
        # prints to contradict it, is evidence — not a phantom.
        work, pack_id = self._series_with_pack(
            "Pack Only Show", 0, "Pack Only Show S01 Complete 108EP 720p")
        self.assertEqual(len(self._episode_numbers(work["id"])), 108)
        summary = self.project(reset=False)
        self.assertEqual(len(self._episode_numbers(work["id"])), 108)
        self.assertEqual(self._pack_link_count(pack_id), 108)
        self.assertEqual(summary["pack_phantom_links_pruned"], 0)
        self.assertEqual(summary["episodes_pruned"], 0)


class RepairPenguinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "penguin.db"
        self.conn = build_fixture(self.db)
        self.csv = Path(self.tmp.name) / "rollback.csv"

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def counts(self):
        c = self.conn
        return {
            "episodes": c.execute(
                "SELECT COUNT(*) FROM cat_episodes WHERE work_id = 4179"
            ).fetchone()[0],
            "links": c.execute(
                "SELECT COUNT(*) FROM cat_release_episodes re"
                " JOIN cat_episodes e ON e.id = re.episode_id"
                " WHERE e.work_id = 4179").fetchone()[0],
            "work_count": c.execute(
                "SELECT episode_count FROM cat_works WHERE id = 4179"
            ).fetchone()[0],
        }

    def test_dry_run_writes_nothing_but_reports_the_plan(self):
        before = self.counts()
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv)])
        self.assertEqual(rc, 0)
        self.assertEqual(self.counts(), before)
        self.assertTrue(self.csv.exists())
        rows = fix.read_rollback(self.csv)
        self.assertEqual(
            sum(1 for a, _ in rows if a == "delete_episode"), 102)
        self.assertEqual(
            sum(1 for a, _ in rows if a == "delete_link"), 506)
        self.assertEqual(
            sum(1 for a, _ in rows if a == "insert_link"), 41)

    def test_apply_repairs_and_verifies(self):
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv),
                       "--apply"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.counts(), {
            "episodes": 8, "links": 89, "work_count": 8})
        self.assertEqual(
            self.conn.execute(
                "SELECT number, absolute_number FROM cat_episodes"
                " ORDER BY number").fetchall(),
            [(n, n) for n in range(1, 9)])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cat_episodes WHERE title IN"
                " ('Server', 'Filesforever Mirror')").fetchone()[0], 0)
        # Best print is now the single-episode print, not the pack.
        self.assertEqual(
            self.conn.execute(
                "SELECT DISTINCT best_release_id FROM cat_episodes"
            ).fetchall(),
            [(194801,), (194802,), (194803,), (194804,), (194805,),
             (194806,), (194807,), (194808,)])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cat_release_episodes"
                " WHERE release_id = 194861").fetchone()[0], 1)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cat_release_episodes"
                " WHERE release_id = 194978").fetchone()[0], 8)
        self.assertEqual(fix.verify(self.conn), [])

    def test_restore_reverses_an_apply(self):
        self.assertEqual(fix.main(
            ["--db", str(self.db), "--rollback-csv", str(self.csv),
             "--apply"]), 0)
        before = self.counts()
        self.assertEqual(before["episodes"], 8)
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv),
                       "--restore"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.counts()["episodes"], 110)
        self.assertEqual(self.counts()["links"], 554)
        self.assertEqual(self.counts()["work_count"], 110)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM cat_episodes WHERE season_id = 5000"
            ).fetchone()[0], 2)

    def test_second_apply_is_a_noop(self):
        self.assertEqual(fix.main(
            ["--db", str(self.db), "--rollback-csv", str(self.csv),
             "--apply"]), 0)
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv),
                       "--apply"])
        self.assertEqual(rc, 0)

    def test_wrong_work_aborts_without_writing(self):
        self.conn.execute(
            "UPDATE cat_works SET title = 'Not Penguin' WHERE id = 4179")
        self.conn.commit()
        before = self.counts()
        rc = fix.main(["--db", str(self.db), "--rollback-csv", str(self.csv),
                       "--apply"])
        self.assertEqual(rc, 2)
        self.assertEqual(self.counts(), before)

class CarryoverFixTests(ProjectionTestCase):
    """Projection carry-over fix: fill-only-empty upsert, first-valid
    rating, posts.duration runtime, director/cast columns, remap-aware
    year fallback (see ~/workspace/projection-carryover/ANALYSIS.md §3)."""

    def test_duration_parser_accepts_measured_formats(self):
        parse = catalog_v2.parse_duration_minutes
        # "NN min"
        self.assertEqual(parse("90 min"), 90)
        self.assertEqual(parse("26min"), 26)
        # "Hh Mmin"
        self.assertEqual(parse("2h 24min"), 144)
        self.assertEqual(parse("1h 53m"), 113)
        # "Hh"
        self.assertEqual(parse("2h"), 120)
        # "HH:MM:SS" (trailing " hours." tolerated)
        self.assertEqual(parse("02:20:00"), 140)
        self.assertEqual(parse("02:06:51 hours."), 126)
        # "MM:SS"
        self.assertEqual(parse("26:00"), 26)
        self.assertEqual(parse("48:59"), 48)
        # Bare integer: 5-600 = minutes, > 600 = seconds
        self.assertEqual(parse("90"), 90)
        self.assertEqual(parse("5400"), 90)
        self.assertEqual(parse("600"), 600)

    def test_duration_parser_rejects_out_of_range_and_garbage(self):
        parse = catalog_v2.parse_duration_minutes
        self.assertIsNone(parse(None))
        self.assertIsNone(parse(""))
        self.assertIsNone(parse("N/A"))
        self.assertIsNone(parse("soon"))
        self.assertIsNone(parse("1.5h"))
        # Below the 5-minute floor.
        self.assertIsNone(parse("3"))
        self.assertIsNone(parse("0"))
        self.assertIsNone(parse("0:03"))
        # Above the 600-minute ceiling, as minutes and as seconds.
        self.assertIsNone(parse("10:30:00"))
        self.assertIsNone(parse("40000"))
        # A duration that is only a label, not a time.
        self.assertIsNone(parse("Part 2"))

    def test_post_duration_carries_into_runtime_minutes(self):
        post_id = self.add_post("site-a", "https://a.test/duration-film/",
                                clean_title="Duration Film", year=2024)
        self.conn.execute("UPDATE posts SET duration = ? WHERE id = ?",
                          ("2h 24min", post_id))
        self.conn.commit()
        seconds_id = self.add_post("site-a", "https://a.test/seconds-film/",
                                   clean_title="Seconds Film", year=2024)
        self.conn.execute("UPDATE posts SET duration = ? WHERE id = ?",
                          ("5400", seconds_id))
        self.conn.commit()
        self.project()
        self.assertEqual(self.works("Duration Film", 2024)[0]["runtime_minutes"], 144)
        self.assertEqual(self.works("Seconds Film", 2024)[0]["runtime_minutes"], 90)

    def test_post_duration_wins_over_label_runtime(self):
        post_id = self.add_post("site-a", "https://a.test/post-wins-film/",
                                clean_title="Post Wins Film", year=2024, releases=[
                                    {"release_title": "Post Wins Film 1080p 120min WEB-DL",
                                     "quality": "1080p"}])
        self.conn.execute("UPDATE posts SET duration = ? WHERE id = ?",
                          ("90 min", post_id))
        self.conn.commit()
        self.project()
        self.assertEqual(self.works("Post Wins Film", 2024)[0]["runtime_minutes"], 90,
                         "post duration wins; the label-derived fallback only fills NULL")

    def test_first_valid_rating_skips_invalid(self):
        first = self.add_post("site-a", "https://a.test/rating-film/",
                              clean_title="Rating Film", year=2024)
        self.conn.execute("UPDATE posts SET imdb_rating = ? WHERE id = ?",
                          ("100", first))
        self.conn.commit()
        second = self.add_post("site-b", "https://b.test/rating-film/",
                               clean_title="Rating Film", year=2024)
        self.conn.execute("UPDATE posts SET imdb_rating = ? WHERE id = ?",
                          ("7.8", second))
        self.conn.commit()
        self.project()
        work = self.works("Rating Film", 2024)[0]
        self.assertEqual(work["imdb_rating"], 7.8,
                         "the invalid first rating must not block a later valid one")

    def test_invalid_only_rating_stays_null(self):
        post_id = self.add_post("site-a", "https://a.test/percent-film/",
                                clean_title="Percent Film", year=2024)
        self.conn.execute("UPDATE posts SET imdb_rating = ? WHERE id = ?",
                          ("100", post_id))
        self.conn.commit()
        self.project()
        self.assertIsNone(self.works("Percent Film", 2024)[0]["imdb_rating"],
                          "a percent filed as a rating is rejected, never divided")

    def test_fill_only_empty_never_clobbers_or_upgrades(self):
        post_id = self.add_post("site-a", "https://a.test/fill-film/",
                                clean_title="Fill Film", year=2024)
        self.project()
        work = self.works("Fill Film", 2024)[0]
        self.assertEqual(work["synopsis"], "Fill Film synopsis")
        self.assertEqual(work["poster_url"], "https://cdn/poster.jpg")
        self.assertEqual(work["imdb_rating"], 7.5)
        # The ledger changes: the post loses its synopsis and gains a new
        # poster + rating. A re-projection must keep the stored values.
        self.conn.execute("UPDATE posts SET synopsis = NULL, poster_url = ?,"
                          " imdb_rating = ? WHERE id = ?",
                          ("https://cdn/poster-v2.jpg", 8.5, post_id))
        self.conn.commit()
        self.project(reset=False)
        kept = self.works("Fill Film", 2024)[0]
        self.assertEqual(kept["id"], work["id"], "work id must be stable")
        self.assertEqual(kept["synopsis"], "Fill Film synopsis",
                         "a recomputed NULL must not wipe the stored synopsis")
        self.assertEqual(kept["poster_url"], "https://cdn/poster.jpg",
                         "fill-only-empty never upgrades a stored poster")
        self.assertEqual(kept["imdb_rating"], 7.5,
                         "fill-only-empty never upgrades a stored rating")

    def test_fill_only_empty_fills_when_empty(self):
        post_id = self.add_post("site-a", "https://a.test/refill-film/",
                                clean_title="Refill Film", year=2024)
        self.project()
        work = self.works("Refill Film", 2024)[0]
        self.conn.execute("UPDATE cat_works SET synopsis = NULL WHERE id = ?",
                          (work["id"],))
        self.conn.commit()
        self.project(reset=False)
        refilled = self.works("Refill Film", 2024)[0]
        self.assertEqual(refilled["id"], work["id"], "work id must be stable")
        self.assertEqual(refilled["synopsis"], "Refill Film synopsis",
                         "an empty stored field is filled from the post")

    def test_director_and_cast_populate(self):
        post_id = self.add_post("site-a", "https://a.test/credits-film/",
                                clean_title="Credits Film", year=2024)
        self.conn.execute("UPDATE posts SET director = ?, cast_names = ? WHERE id = ?",
                          ("A Director", "Actor One, Actor Two", post_id))
        self.conn.commit()
        self.project()
        work = self.works("Credits Film", 2024)[0]
        self.assertEqual(work["director"], "A Director")
        self.assertEqual(work["cast_names"], "Actor One, Actor Two")

    def test_director_placeholder_does_not_claim_slot(self):
        first = self.add_post("site-a", "https://a.test/placeholder-film/",
                              clean_title="Placeholder Film", year=2024)
        self.conn.execute("UPDATE posts SET director = ? WHERE id = ?",
                          ("unknown", first))
        self.conn.commit()
        second = self.add_post("site-b", "https://b.test/placeholder-film/",
                               clean_title="Placeholder Film", year=2024)
        self.conn.execute("UPDATE posts SET director = ? WHERE id = ?",
                          ("Real Director", second))
        self.conn.commit()
        only = self.add_post("site-a", "https://a.test/only-placeholder-film/",
                             clean_title="Only Placeholder Film", year=2024)
        self.conn.execute("UPDATE posts SET director = ? WHERE id = ?",
                          ("[]", only))
        self.conn.commit()
        self.project()
        self.assertEqual(self.works("Placeholder Film", 2024)[0]["director"],
                         "Real Director",
                         "a placeholder donor must not claim the director slot")
        self.assertIsNone(self.works("Only Placeholder Film", 2024)[0]["director"],
                          "a work whose only director is a placeholder stays NULL")

    def test_remapped_year_fallback(self):
        # Head post (lower id) has no year; the only year-bearing post
        # arrives via a fold-journal remap. Before the fix the work stayed
        # year-less (native_year ignores remapped posts and the head has none).
        self.add_post("site-a", "https://a.test/remap-year-film/",
                      title="Remap Year Film",
                      clean_title="Remap Year Film", year=None)
        self.add_post("site-b", "https://b.test/remap-year-film/",
                      title="Remap Year Film",
                      clean_title="Remap Year Film", year=2020)
        self.conn.executescript(dedup_fold.FOLD_JOURNAL_DDL)
        self.conn.execute(
            "INSERT INTO dedup_fold_journal (survivor_id, merged_id,"
            " survivor_work_key, merged_work_key, title, year, rule,"
            " folded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (1, 2, "movie:remap year film:ny", "movie:remap year film:2020",
             "Remap Year Film", 2020, dedup_fold.MISFILE_RULE, 1000.0))
        self.conn.commit()
        self.project()
        works = self.works("Remap Year Film")
        self.assertEqual(len(works), 1, "both posts fold into one work")
        self.assertEqual(works[0]["work_key"], "movie:remap year film:ny")
        self.assertEqual(works[0]["year"], 2020,
                         "first remapped post's year is the fallback")



class DenylistTests(ProjectionTestCase):
    """G1.1: the `adult_denylist` DDL, the exposed-works derivation, and the
    refresh script (`adult_denylist.py`) — the maintenance mechanism until
    the merge/projector path owns the precomputed column."""

    def _expose(self):
        """One public work with a flagged post folded into it (the G1.1
        shape), one flagged work of its own, one clean public work."""
        self.add_post("vegamovies", "https://vegamovies.test/example-film/",
                      clean_title="Example Film", year=2024)
        flagged_post = self.add_post(
            "hdhub4u", "https://hdhub4u.test/flagged-twin/",
            clean_title="Flagged Twin", year=2024, is_18_plus=1)
        self.add_post("multimovies", "https://multimovies.test/clean-film/",
                      clean_title="Clean Film", year=2024)
        self.project()
        work_id = int(self.works("Example Film")[0]["id"])
        self.conn.execute(
            "INSERT OR REPLACE INTO cat_work_sites"
            " (work_id, source_site, post_id, page_url, page_title)"
            " VALUES (?, 'hdhub4u', ?, ?, 'folded flagged post')",
            (work_id, flagged_post, "https://hdhub4u.test/flagged-twin/"))
        self.conn.commit()
        return work_id, flagged_post

    def test_ddl_creates_the_denylist_table(self):
        self.project()
        cols = [row[1] for row in self.conn.execute(
            "PRAGMA table_info(adult_denylist)")]
        self.assertEqual(cols, ["work_id", "source", "decided_at"])

    def test_derivation_finds_only_the_exposed_public_work(self):
        work_id, _flagged = self._expose()
        self.assertEqual(adult_denylist.derive_exposed(self.conn), [work_id])
        flagged_work = int(self.works("Flagged Twin")[0]["id"])
        clean_work = int(self.works("Clean Film")[0]["id"])
        self.assertNotIn(flagged_work, adult_denylist.derive_exposed(self.conn))
        self.assertNotIn(clean_work, adult_denylist.derive_exposed(self.conn))

    def test_assertion_is_zero_only_with_the_denylist_leg(self):
        work_id, _flagged = self._expose()
        self.assertEqual(adult_denylist.assertion_counts(self.conn), (1, 1))
        result = adult_denylist.refresh(
            self.conn, source="g11-derivation-20261205",
            decided_at="2026-12-05T23:30:00+05:00")
        self.conn.commit()
        self.assertEqual(result, {"derived": 1, "inserted": 1, "already": 0,
                                  "pruned": []})
        self.assertEqual(adult_denylist.assertion_counts(self.conn), (1, 0))

    def test_refresh_never_deletes_without_prune(self):
        work_id, flagged_post = self._expose()
        adult_denylist.refresh(self.conn, source="g11-derivation-20261205",
                               decided_at="2026-12-05T23:30:00+05:00")
        self.conn.commit()
        # The flagged post is un-folded: the work is no longer exposed.
        self.conn.execute(
            "DELETE FROM cat_work_sites WHERE work_id = ? AND post_id = ?",
            (work_id, flagged_post))
        self.conn.commit()
        result = adult_denylist.refresh(
            self.conn, source="g11-derivation-20261205",
            decided_at="2026-12-05T23:30:00+05:00")
        self.conn.commit()
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["pruned"], [])
        self.assertEqual(adult_denylist.current_denylist(self.conn), [work_id])
        # Only the explicit --prune removes it, and names it.
        result = adult_denylist.refresh(
            self.conn, source="g11-derivation-20261205",
            decided_at="2026-12-05T23:30:00+05:00", prune=True)
        self.conn.commit()
        self.assertEqual(result["pruned"], [work_id])
        self.assertEqual(adult_denylist.current_denylist(self.conn), [])

    def test_denylist_survives_reprojection(self):
        work_id, _flagged = self._expose()
        adult_denylist.refresh(self.conn, source="g11-derivation-20261205",
                               decided_at="2026-12-05T23:30:00+05:00")
        self.conn.commit()
        self.project()
        self.assertEqual(adult_denylist.current_denylist(self.conn), [work_id])

    def test_cli_report_apply_assert(self):
        work_id, _flagged = self._expose()
        db = str(self.db_path)
        # Report-only writes nothing: the denylist stays empty.
        self.assertEqual(adult_denylist.main([db]), 0)
        self.assertEqual(adult_denylist.current_denylist(self.conn), [])
        # --assert fails while the work is still exposed.
        self.assertEqual(adult_denylist.main([db, "--assert"]), 1)
        # --apply inserts it; --assert then passes.
        self.assertEqual(adult_denylist.main([db, "--apply"]), 0)
        self.assertEqual(adult_denylist.current_denylist(self.conn), [work_id])
        self.assertEqual(adult_denylist.main([db, "--assert"]), 0)
        # A second --apply is a no-op (idempotent upsert).
        self.assertEqual(adult_denylist.main([db, "--apply"]), 0)
        self.assertEqual(adult_denylist.current_denylist(self.conn), [work_id])

class DubStatusMigrationTests(unittest.TestCase):
    """Auto-grow pipeline (2026-12-07, design §6): `cat_works.dub_status`.

    The column is the pipeline's admission field: 'dual' / 'hindi_dubbed' /
    'not_hindi_dubbed', NULL while undetermined. Fresh databases get it
    from the DDL with a CHECK; legacy databases get it from the guarded
    ALTER in `_migrate_projection_columns`; the backfill derives it from
    DB-held evidence and never guesses.
    """

    LEGACY_WORKS = """CREATE TABLE cat_works (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        work_key TEXT UNIQUE NOT NULL,
        title TEXT NOT NULL,
        industry TEXT,
        country TEXT,
        is_18_plus INTEGER NOT NULL DEFAULT 0
    )"""

    def _columns(self, conn, table):
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}

    def test_fresh_ddl_has_dub_status_column(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(catalog_v2.DDL)
        self.assertIn("dub_status", self._columns(conn, "cat_works"))
        for key, title, dub in [
                ("imdb:tt1", "Dual Film", "dual"),
                ("imdb:tt2", "Hindi Film", "hindi_dubbed"),
                ("imdb:tt3", "Plain Film", "not_hindi_dubbed")]:
            conn.execute("INSERT INTO cat_works (work_key, title, dub_status,"
                         " updated_at) VALUES (?, ?, ?, 0)", (key, title, dub))
        conn.execute("INSERT INTO cat_works (work_key, title, updated_at)"
                     " VALUES ('imdb:tt4', 'Unknown Film', 0)")
        self.assertIsNone(conn.execute(
            "SELECT dub_status FROM cat_works WHERE work_key = 'imdb:tt4'"
        ).fetchone()[0])
        # Plain TEXT on purpose, no CHECK: fixtures bulk-fill unmentioned
        # TEXT columns with '' (test_dedup_fold.insert_row), and a CHECK
        # would break them. The value set is enforced in code, not SQL.
        conn.close()

    def test_migrate_adds_column_to_legacy_db_and_is_idempotent(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(self.LEGACY_WORKS)
        conn.execute("INSERT INTO cat_works (work_key, title) VALUES ('imdb:tt1', 'Old Film')")
        conn.commit()
        catalog_v2._migrate_projection_columns(conn)
        self.assertIn("dub_status", self._columns(conn, "cat_works"))
        self.assertIsNone(conn.execute(
            "SELECT dub_status FROM cat_works WHERE work_key = 'imdb:tt1'"
        ).fetchone()[0])
        # Second run is a no-op, not an error.
        catalog_v2._migrate_projection_columns(conn)
        self.assertIn("dub_status", self._columns(conn, "cat_works"))
        conn.close()

    def test_derive_dual_audio_tag(self):
        status, _ = backfill_dub_status.derive_dub_status(
            ["Some Film (2024) Hindi Dubbed Dual Audio [Hindi-English] Download"])
        self.assertEqual(status, "dual")

    def test_derive_hindi_dubbed_tag(self):
        status, _ = backfill_dub_status.derive_dub_status(
            ["Some Film (2024) Hindi Dubbed Download"])
        self.assertEqual(status, "hindi_dubbed")

    def test_derive_conflicting_tags_dual_wins(self):
        # One post says Hindi Dubbed, another says Dual Audio: the dual
        # track exists, so the work is dual (design §6).
        status, _ = backfill_dub_status.derive_dub_status(
            ["Some Film Hindi Dubbed Download",
             "Some Film Dual Audio Hindi-English Download"])
        self.assertEqual(status, "dual")

    def test_derive_bollywood_original_without_tag(self):
        status, _ = backfill_dub_status.derive_dub_status(
            ["Some Film (2024) Download"], None, "Bollywood", "India")
        self.assertEqual(status, "not_hindi_dubbed")

    def test_derive_english_only_language_label(self):
        status, _ = backfill_dub_status.derive_dub_status(
            ["Some Film (2024) Download"], "English", "Hollywood", "USA")
        self.assertEqual(status, "not_hindi_dubbed")

    def test_derive_bare_hindi_label_is_undeterminable(self):
        # A bare "Hindi" label could be a Hindi-only dub or an unlabelled
        # dual track — the design forbids guessing (rule 6).
        status, _ = backfill_dub_status.derive_dub_status(
            ["Some Film (2024) Download"], "Hindi", "Hollywood", "USA")
        self.assertIsNone(status)

    def test_derive_no_evidence_is_undeterminable(self):
        status, _ = backfill_dub_status.derive_dub_status(
            ["Some Film (2024) Download"], None, "Hollywood", "USA")
        self.assertIsNone(status)

    def _backfill_db(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(self.LEGACY_WORKS)
        conn.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, title TEXT)")
        conn.execute("CREATE TABLE cat_work_sites (work_id INTEGER NOT NULL,"
                     " post_id INTEGER NOT NULL)")
        works = [
            (1, "imdb:tt1", "Dual Film", "Hollywood", "USA", 0),
            (2, "imdb:tt2", "Hindi Film", "Bollywood", "India", 0),
            (3, "imdb:tt3", "Plain Bollywood", "Bollywood", "India", 0),
            (4, "imdb:tt4", "Plain Hollywood", "Hollywood", "USA", 0),
            (5, "imdb:tt5", "Adult Dual", "Hollywood", "USA", 1),
        ]
        conn.executemany(
            "INSERT INTO cat_works (id, work_key, title, industry, country,"
            " is_18_plus) VALUES (?, ?, ?, ?, ?, ?)", works)
        conn.executemany(
            "INSERT INTO posts (id, title) VALUES (?, ?)", [
                (11, "Dual Film (2024) Dual Audio [Hindi-English] Download"),
                (12, "Hindi Film (2024) Hindi Dubbed Download"),
                (13, "Plain Bollywood (2024) Download"),
                (14, "Plain Hollywood (2024) Download"),
                (15, "Adult Dual (2024) Dual Audio Download"),
            ])
        conn.executemany(
            "INSERT INTO cat_work_sites (work_id, post_id) VALUES (?, ?)",
            [(1, 11), (2, 12), (3, 13), (4, 14), (5, 15)])
        conn.commit()
        return conn

    def test_backfill_writes_derived_values_and_leaves_unknown_null(self):
        conn = self._backfill_db()
        summary = backfill_dub_status.backfill(conn, apply=True)
        self.assertEqual(summary["scanned"], 4)  # adult work skipped
        self.assertEqual(summary["written"], 3)
        self.assertEqual(summary["by_value"],
                         {"dual": 1, "hindi_dubbed": 1, "not_hindi_dubbed": 1})
        self.assertEqual(summary["undeterminable"], 1)
        self.assertEqual(summary["skipped_adult"], 1)
        got = {r[0]: r[1] for r in conn.execute(
            "SELECT id, dub_status FROM cat_works ORDER BY id")}
        self.assertEqual(got[1], "dual")
        self.assertEqual(got[2], "hindi_dubbed")
        self.assertEqual(got[3], "not_hindi_dubbed")
        self.assertIsNone(got[4])  # Hollywood, no tag: undeterminable
        self.assertIsNone(got[5])  # adult: skipped, still NULL
        # Second run is idempotent: nothing left to write.
        summary2 = backfill_dub_status.backfill(conn, apply=True)
        self.assertEqual(summary2["scanned"], 1)
        self.assertEqual(summary2["written"], 0)
        conn.close()

    def test_backfill_dry_run_writes_nothing(self):
        conn = self._backfill_db()
        summary = backfill_dub_status.backfill(conn, apply=False)
        self.assertEqual(summary["written"], 0)
        self.assertEqual(summary["by_value"],
                         {"dual": 1, "hindi_dubbed": 1, "not_hindi_dubbed": 1})
        self.assertEqual(conn.execute(
            "SELECT COUNT(*) FROM cat_works WHERE dub_status IS NOT NULL"
        ).fetchone()[0], 0)
        conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
