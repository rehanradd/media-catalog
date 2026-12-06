#!/usr/bin/env python3
"""Tests for the orphan sweep (Fast_Fetch/orphan_sweep.py).

Every case builds a real fixture catalog the same way production does —
posts through ``fast_fetch.save_scraped_data``, works/prints/links through
``catalog_v2.project`` — then creates the orphan condition the way the live
catalog does (a re-key + incremental re-projection, or a fold-journal row),
and asserts the sweep classifies, plans, applies and rolls back correctly.

    python3 -S Fast_Fetch/test_orphan_sweep.py
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

sys_path = str(Path(__file__).parent.resolve())
if sys_path not in __import__("sys").path:
    __import__("sys").path.insert(0, sys_path)

import catalog_v2  # noqa: E402
import dedup_fold  # noqa: E402
import fast_fetch  # noqa: E402
import orphan_sweep  # noqa: E402
import viewer  # noqa: E402


def _row(conn, sql, *args):
    conn.row_factory = sqlite3.Row
    return conn.execute(sql, args).fetchone()


class SweepFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "catalog.db"
        self._patches = [
            unittest.mock.patch.object(fast_fetch, "DB_PATH", self.db_path),
            unittest.mock.patch.object(viewer, "DB_PATH", self.db_path),
        ]
        for patcher in self._patches:
            patcher.start()
        fast_fetch.init_db(self.db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        catalog_v2.ensure_schema(self.conn)
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        for patcher in self._patches:
            patcher.stop()
        self.tmp.cleanup()

    # ---- ledger builders (same shape as test_catalog_v2) ------------------ #
    def add_post(self, site, url, *, title=None, clean_title="Example Film", year=2024,
                 content_type="movie", imdb_id=None, tmdb_id=None, is_18_plus=0,
                 is_animated=0, canonical_key=None, releases=()):
        data = {
            "url": url, "slug": url.rstrip("/").split("/")[-1],
            "title": title or f"{clean_title} ({year})",
            "clean_title": clean_title, "year": year, "content_type": content_type,
            "seasons": None, "poster_url": "https://cdn/poster.jpg", "backdrop_urls": None,
            "imdb_rating": 7.5, "genres": '["Action"]', "synopsis": f"{clean_title} synopsis",
            "is_18_plus": is_18_plus, "is_animated": is_animated, "source_site": site,
            "industry": "Bollywood", "country": "India", "language": "Hindi",
            # The ledger keys by title+year, so two posts of one film
            # collapse into one row — unless the supplied key carries a
            # season suffix (the _s<N> exception in ledger_canonical_key).
            # Series fixtures pass one to keep their season posts apart.
            "canonical_key": canonical_key or fast_fetch.generate_canonical_key(clean_title, year),
            "tmdb_id": tmdb_id, "imdb_id": imdb_id,
            "releases": [dict(r) for r in releases],
        }
        data["releases"] = [self._release(data, r) for r in releases]
        post_id = fast_fetch.save_scraped_data(data, enrich_metadata=False, ensure_db=False)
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
        return {
            "release_title": spec.get("release_title", f"{post['clean_title']} 1080p"),
            "season": spec.get("season", ""), "episode": spec.get("episode", ""),
            "quality": spec.get("quality", "1080p"), "codec": spec.get("codec", "x264"),
            "size": spec.get("size", "1.5GB"), "languages": spec.get("languages", '["Hindi"]'),
            "intermediate_url": spec.get("intermediate_url", ""),
            "origin_url": spec.get("origin_url", ""),
            "source_site": spec.get("source_site", ""),
            "sources": spec.get("sources", []),
        }

    def project(self, reset=True):
        self.conn.commit()
        return catalog_v2.project(self.conn, rev=1, verbose=False, reset=reset)

    # ---- helpers ----------------------------------------------------------- #
    def work_by_key(self, key):
        return _row(self.conn, "SELECT * FROM cat_works WHERE work_key = ?", key)

    def counts(self):
        return {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("cat_works", "cat_releases", "cat_links")}

    def snapshot(self, work_id):
        """Full row dicts for a work and everything under it."""
        out = {}
        for table, col in (("cat_works", "id"), ("cat_releases", "work_id"),
                           ("cat_links", "work_id"), ("cat_work_sites", "work_id")):
            out[table] = [dict(r) for r in self.conn.execute(
                f"SELECT * FROM {table} WHERE {col} = ? ORDER BY rowid", (work_id,))]
        return out

    def backup_copy(self):
        self.conn.commit()
        bak = Path(self.tmp.name) / "backup.db"
        shutil.copyfile(self.db_path, bak)
        return bak

    def apply(self, orphan_ids, backup=None):
        bak = backup or self.backup_copy()
        arch = Path(self.tmp.name) / "rollback.jsonl"
        report = orphan_sweep.sweep(self.conn, orphan_ids, backup_path=bak,
                                    rollback_path=arch, apply=True)
        return report, arch

    def _source(self, url, status="active"):
        return {"source_url": url, "final_url": url, "status": status,
                "service": "testhost", "kind": "file"}


class IdUpgradeTests(SweepFixture):
    def test_id_upgrade_merges_and_journals(self):
        # A post carrying BOTH ids mints an imdb:-keyed work that also stores
        # the tmdb id. When the post's imdb id is later removed, the post
        # re-keys to tmdb: and orphans the imdb work — which still carries
        # the tmdb id, so the twin is found by id, not by title.
        pid = self.add_post("site-a", "https://a.example/film", clean_title="Upgrade Film",
                            year=2020, imdb_id="tt1234567", tmdb_id=123, releases=[{
                                "release_title": "Upgrade Film 1080p",
                                "sources": [self._source("https://cdn.example/f1.mkv")]}])
        self.project()
        w1 = self.work_by_key("imdb:tt1234567")
        self.assertIsNotNone(w1)
        self.assertEqual(w1["tmdb_id"], 123)
        self.conn.execute("UPDATE posts SET imdb_id = NULL WHERE id = ?", (pid,))
        self.project(reset=False)
        w2 = self.work_by_key("tmdb:123")
        self.assertIsNotNone(w2)
        self.assertEqual(self.counts()["cat_works"], 2)
        recs = orphan_sweep.classify(self.conn, [w1["id"]])
        self.assertEqual(recs[0]["class"], "id_upgrade")
        self.assertEqual(recs[0]["target"], w2["id"])
        before = self.counts()
        report, arch = self.apply([w1["id"]])
        self.assertEqual(report["totals"]["merged"], 1)
        self.assertIsNone(self.work_by_key("imdb:tt1234567"))
        # The survivor kept its prints (the orphan's were duplicates).
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM cat_releases WHERE work_id = ?",
                              (w2["id"],)).fetchone()[0], 1)
        self.assertEqual(self.counts()["cat_works"], before["cat_works"] - 1)
        # No dangling references, journal row present.
        for table in orphan_sweep.WORK_ID_TABLES:
            n = self.conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE work_id = ?", (w1["id"],)).fetchone()[0]
            self.assertEqual(n, 0, table)
        j = _row(self.conn, "SELECT * FROM orphan_sweep_journal WHERE merged_work_id = ?",
                 w1["id"])
        self.assertIsNotNone(j)
        self.assertEqual(j["survivor_work_id"], w2["id"])
        self.assertEqual(j["rule"], "id_upgrade")
        self.assertTrue(Path(arch).is_file())


class KeyTwinTests(SweepFixture):
    def test_key_twin_merges(self):
        # Two season posts of one show: the ledger keeps them apart via the
        # _s<N> canonical-key exception, but the projector files both under
        # one series work — until the second post carries an IMDb id, so it
        # mints the imdb work; then the first post gains the same id and the
        # series work is orphaned with a live twin.
        pid_a = self.add_post("site-a", "https://a.example/twin", clean_title="Twin Show",
                              year=2020, content_type="series", canonical_key="twin-show_s1",
                              releases=[{"release_title": "Twin Show S01 1080p",
                                         "sources": [self._source("https://cdn.example/t1.mkv")]}])
        self.add_post("site-b", "https://b.example/twin", clean_title="Twin Show",
                      year=2020, content_type="series", canonical_key="twin-show_s2",
                      imdb_id="tt7654321", releases=[{
                          "release_title": "Twin Show S01 1080p",
                          "sources": [self._source("https://cdn.example/t1.mkv")]}])
        self.project()
        w1 = self.work_by_key("series:twin show:2020")
        w2 = self.work_by_key("imdb:tt7654321")
        self.assertIsNotNone(w1)
        self.assertIsNotNone(w2)
        self.conn.execute("UPDATE posts SET imdb_id = ? WHERE id = ?", ("tt7654321", pid_a))
        self.project(reset=False)
        recs = orphan_sweep.classify(self.conn, [w1["id"]])
        self.assertEqual(recs[0]["class"], "key_twin")
        self.assertEqual(recs[0]["target"], w2["id"])
        self.apply([w1["id"]])
        self.assertIsNone(self.work_by_key("series:twin show:2020"))
        self.assertIsNotNone(self.work_by_key("imdb:tt7654321"))


class FoldTests(SweepFixture):
    def _fold_fixture(self):
        self.add_post("site-a", "https://a.example/fold", clean_title="Fold Film", year=2021,
                      releases=[{"release_title": "Fold Film 1080p",
                                 "sources": [self._source("https://cdn.example/f1080.mkv")]},
                                {"release_title": "Fold Film 720p Unique",
                                 "origin_url": "https://a.example/fold/720p",
                                 "sources": [self._source("https://cdn.example/f720.mkv")]}])
        self.add_post("site-b", "https://b.example/fold", clean_title="Fold Film", year=2020,
                      releases=[{"release_title": "Fold Film 1080p",
                                 "sources": [self._source("https://cdn.example/f1080.mkv")]}])
        self.project()
        mis = self.work_by_key("movie:fold film:2021")
        surv = self.work_by_key("movie:fold film:2020")
        self.assertIsNotNone(mis)
        self.assertIsNotNone(surv)
        self.conn.execute(dedup_fold.FOLD_JOURNAL_DDL)
        self.conn.execute(
            "INSERT INTO dedup_fold_journal (survivor_id, merged_id, survivor_work_key,"
            " merged_work_key, title, year, rule, folded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (surv["id"], mis["id"], surv["work_key"], mis["work_key"],
             "Fold Film", 2020, "year-misfile", time.time()))
        self.conn.commit()
        self.project(reset=False)
        return mis, surv

    def test_fold_merges(self):
        mis, surv = self._fold_fixture()
        recs = orphan_sweep.classify(self.conn, [mis["id"]])
        self.assertEqual(recs[0]["class"], "fold")
        self.assertEqual(recs[0]["target"], surv["id"])
        self.apply([mis["id"]])
        self.assertIsNone(self.work_by_key("movie:fold film:2021"))
        self.assertIsNotNone(self.work_by_key("movie:fold film:2020"))

    def test_genuine_print_is_repointed_not_deleted(self):
        # The raw release row for the orphan's unique 720p print is gone
        # from the ledger before the re-projection, so the survivor never
        # builds it: the orphan's print is genuine content, not a duplicate.
        self.add_post("site-a", "https://a.example/fold", clean_title="Fold Film", year=2021,
                      releases=[{"release_title": "Fold Film 1080p",
                                 "sources": [self._source("https://cdn.example/f1080.mkv")]},
                                {"release_title": "Fold Film 720p Unique",
                                 "origin_url": "https://a.example/fold/720p",
                                 "sources": [self._source("https://cdn.example/f720.mkv")]}])
        self.add_post("site-b", "https://b.example/fold", clean_title="Fold Film", year=2020,
                      releases=[{"release_title": "Fold Film 1080p",
                                 "sources": [self._source("https://cdn.example/f1080.mkv")]}])
        self.project()
        mis = self.work_by_key("movie:fold film:2021")
        surv = self.work_by_key("movie:fold film:2020")
        self.conn.execute("DELETE FROM releases WHERE release_title = ?", ("Fold Film 720p Unique",))
        self.conn.execute(dedup_fold.FOLD_JOURNAL_DDL)
        self.conn.execute(
            "INSERT INTO dedup_fold_journal (survivor_id, merged_id, survivor_work_key,"
            " merged_work_key, title, year, rule, folded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (surv["id"], mis["id"], surv["work_key"], mis["work_key"],
             "Fold Film", 2020, "year-misfile", time.time()))
        self.conn.commit()
        self.project(reset=False)
        planned = orphan_sweep.plan(self.conn, orphan_sweep.classify(self.conn, [mis["id"]]))
        acts = planned["actions"]
        self.assertEqual(len(acts), 1)
        dispositions = {p["disposition"] for p in acts[0]["prints"]}
        self.assertIn("repoint", dispositions)
        self.assertIn("delete", dispositions)
        self.apply([mis["id"]])
        # The unique 720p print now lives under the survivor, with its link.
        row = _row(self.conn,
                   "SELECT * FROM cat_releases WHERE work_id = ? AND label = ?",
                   surv["id"], "Fold Film 720p Unique")
        self.assertIsNotNone(row)
        link = _row(self.conn, "SELECT * FROM cat_links WHERE release_id = ?", row["id"])
        self.assertIsNotNone(link)
        self.assertEqual(link["work_id"], surv["id"])


class ConflictTests(SweepFixture):
    def _insert_work(self, key, title, year, imdb_id=None, tmdb_id=None, flag=0):
        cur = self.conn.execute(
            "INSERT INTO cat_works (work_key, title, year, work_type, is_18_plus,"
            " imdb_id, tmdb_id, updated_at) VALUES (?, ?, ?, 'movie', ?, ?, ?, ?)",
            (key, title, year, flag, imdb_id, tmdb_id, time.time()))
        self.conn.commit()
        return cur.lastrowid

    def test_conflicting_ids_are_never_merged(self):
        w1 = self._insert_work("movie:clash film:2020", "Clash Film", 2020, imdb_id="tt1111111")
        w2 = self._insert_work("imdb:tt2222222", "Clash Film", 2020, imdb_id="tt2222222")
        recs = orphan_sweep.classify(self.conn, [w1])
        self.assertEqual(recs[0]["class"], "conflict")
        self.assertIsNone(recs[0]["target"])
        before = self.counts()
        report = orphan_sweep.sweep(self.conn, [w1], apply=False)
        self.assertEqual(report["totals"]["review"], 1)
        self.assertEqual(self.counts(), before)

    def test_flag_disagreement_goes_to_review(self):
        # Same season-post shape as the twin test: two ledger rows, one
        # show — one flagged, one not, under different keys.
        pid_a = self.add_post("site-a", "https://a.example/flag", clean_title="Flag Show",
                              year=2020, content_type="series", canonical_key="flag-show_s1",
                              is_18_plus=0, releases=[{
                                  "release_title": "Flag Show S01 1080p",
                                  "sources": [self._source("https://cdn.example/flag.mkv")]}])
        self.add_post("site-b", "https://b.example/flag", clean_title="Flag Show",
                      year=2020, content_type="series", canonical_key="flag-show_s2",
                      is_18_plus=1, imdb_id="tt9999999", releases=[{
                          "release_title": "Flag Show S01 1080p",
                          "sources": [self._source("https://cdn.example/flag.mkv")]}])
        self.project()
        w1 = self.work_by_key("series:flag show:2020")
        w2 = self.work_by_key("imdb:tt9999999")
        self.assertIsNotNone(w1)
        self.assertIsNotNone(w2)
        self.assertEqual(w1["is_18_plus"], 0)
        self.assertEqual(w2["is_18_plus"], 1)
        self.conn.execute("UPDATE posts SET imdb_id = ? WHERE id = ?", ("tt9999999", pid_a))
        self.project(reset=False)
        recs = orphan_sweep.classify(self.conn, [w1["id"]])
        self.assertEqual(recs[0]["class"], "conflict")
        self.assertIn("adult-flag", recs[0]["conflict_reason"])

    def test_post_trace_disagreeing_with_fold_journal_is_conflict(self):
        # Journal says imdb:tt1 folds into imdb:tt2, but the orphan's post
        # now carries imdb:tt3 (a different live work): two candidate
        # survivors, so a human decides — never a blind merge.
        for url, imdb in (("https://a.example/t1", "tt1000001"),
                          ("https://b.example/t2", "tt1000002"),
                          ("https://c.example/t3", "tt1000003")):
            self.add_post("site-a", url, clean_title="Trace Film", year=2020, imdb_id=imdb,
                          releases=[{"release_title": "Trace Film 1080p",
                                     "sources": [self._source(f"https://cdn.example/{imdb}.mkv")]}])
        self.project()
        w1 = self.work_by_key("imdb:tt1000001")
        w2 = self.work_by_key("imdb:tt1000002")
        self.assertIsNotNone(w1)
        self.assertIsNotNone(w2)
        self.conn.execute(dedup_fold.FOLD_JOURNAL_DDL)
        self.conn.execute(
            "INSERT INTO dedup_fold_journal (survivor_id, merged_id, survivor_work_key,"
            " merged_work_key, title, year, rule, folded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (w2["id"], w1["id"], w2["work_key"], w1["work_key"],
             "Trace Film", 2020, "cast", time.time()))
        self.conn.execute(
            "UPDATE posts SET imdb_id = ? WHERE url = ?", ("tt1000003", "https://a.example/t1"))
        self.conn.commit()
        self.project(reset=False)
        recs = orphan_sweep.classify(self.conn, [w1["id"]])
        self.assertEqual(recs[0]["class"], "conflict")
        self.assertIn("post-trace", recs[0]["conflict_reason"])


class StaleTests(SweepFixture):
    # A true stale orphan has NO surviving post and NO twin: the only way
    # to mint one is for the ledger post to go away (a re-key always mints
    # a live twin, which is a merge, not a stale row). So these fixtures
    # delete the post between projections; the cat rows stay behind.
    def _orphan_by_deleting_post(self, post_id):
        self.project()
        self.conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        self.conn.commit()
        self.project(reset=False)

    def test_stale_empty_deletes_only_the_work_row(self):
        pid = self.add_post("site-a", "https://a.example/empty", clean_title="Empty Film",
                            year=2020)
        self._orphan_by_deleting_post(pid)
        w1 = self.work_by_key("movie:empty film:2020")
        self.assertIsNotNone(w1)
        self.assertEqual(w1["release_count"], 0)
        recs = orphan_sweep.classify(self.conn, [w1["id"]])
        self.assertEqual(recs[0]["class"], "stale_empty")
        self.apply([w1["id"]])
        self.assertIsNone(self.work_by_key("movie:empty film:2020"))

    def test_stale_content_with_dead_raw_links_is_deleted(self):
        pid = self.add_post("site-a", "https://a.example/dead", clean_title="Dead Film",
                            year=2020,
                            releases=[{"release_title": "Dead Film 1080p",
                                       "sources": [self._source("https://cdn.example/dead.mkv",
                                                                status="dead")]}])
        self._orphan_by_deleting_post(pid)
        w1 = self.work_by_key("movie:dead film:2020")
        self.assertIsNotNone(w1)
        recs = orphan_sweep.classify(self.conn, [w1["id"]])
        self.assertEqual(recs[0]["class"], "stale_content")
        before = self.counts()
        self.apply([w1["id"]])
        self.assertIsNone(self.work_by_key("movie:dead film:2020"))
        self.assertLess(self.counts()["cat_releases"], before["cat_releases"])
        self.assertLess(self.counts()["cat_links"], before["cat_links"])

    def test_stale_content_with_live_raw_links_is_refused(self):
        pid = self.add_post("site-a", "https://a.example/live", clean_title="Live Film",
                            year=2020,
                            releases=[{"release_title": "Live Film 1080p",
                                       "sources": [self._source("https://cdn.example/live.mkv",
                                                                status="active")]}])
        self._orphan_by_deleting_post(pid)
        w1 = self.work_by_key("movie:live film:2020")
        self.assertIsNotNone(w1)
        recs = orphan_sweep.classify(self.conn, [w1["id"]])
        self.assertEqual(recs[0]["class"], "conflict")
        before = self.counts()
        # Even an --apply leaves a conflict orphan untouched.
        self.apply([w1["id"]])
        self.assertEqual(self.counts(), before)
        self.assertIsNotNone(self.work_by_key("movie:live film:2020"))


class SafetyTests(SweepFixture):
    def _merge_fixture(self):
        self.add_post("site-a", "https://a.example/safe", clean_title="Safe Film", year=2020,
                      releases=[{"release_title": "Safe Film 1080p",
                                 "sources": [self._source("https://cdn.example/safe.mkv")]}])
        self.project()
        w1 = self.work_by_key("movie:safe film:2020")
        self.conn.execute(
            "UPDATE posts SET imdb_id = ? WHERE url = ?", ("tt0000004", "https://a.example/safe"))
        self.project(reset=False)
        return w1

    def test_dry_run_writes_nothing(self):
        w1 = self._merge_fixture()
        before = self.counts()
        report = orphan_sweep.sweep(self.conn, [w1["id"]], apply=False)
        self.assertEqual(report["totals"]["merged"], 1)
        self.assertEqual(self.counts(), before)
        self.assertIsNotNone(self.work_by_key("movie:safe film:2020"))

    def test_apply_without_backup_refuses(self):
        w1 = self._merge_fixture()
        before = self.counts()
        with self.assertRaises(ValueError):
            orphan_sweep.sweep(self.conn, [w1["id"]], backup_path=None,
                               rollback_path=Path(self.tmp.name) / "r.jsonl", apply=True)
        self.assertEqual(self.counts(), before)

    def test_apply_with_stale_backup_refuses(self):
        w1 = self._merge_fixture()
        bak = self.backup_copy()
        # The live DB moves after the backup: the plan is stale, refuse.
        self.add_post("site-b", "https://b.example/other", clean_title="Other Film", year=2021)
        self.conn.commit()
        with self.assertRaises(ValueError):
            orphan_sweep.sweep(self.conn, [w1["id"]], backup_path=bak,
                               rollback_path=Path(self.tmp.name) / "r.jsonl", apply=True)
        self.assertIsNotNone(self.work_by_key("movie:safe film:2020"))

    def test_rollback_restores_exactly(self):
        w1 = self._merge_fixture()
        w2 = self.work_by_key("imdb:tt0000004")
        snap_w1 = self.snapshot(w1["id"])
        snap_w2 = self.snapshot(w2["id"])
        report, arch = self.apply([w1["id"]])
        self.assertIsNone(self.work_by_key("movie:safe film:2020"))
        out = orphan_sweep.rollback(self.conn, arch)
        self.assertGreater(out["restored"]["delete"], 0)
        self.assertEqual(self.snapshot(w1["id"]), snap_w1)
        self.assertEqual(self.snapshot(w2["id"]), snap_w2)


class LinkCollisionTests(SweepFixture):
    """The 2026-12-06 apply failure: a link re-point collides on
    UNIQUE(cat_links.release_id, url) when the survivor's print already
    holds a link with the same URL under a different ledger_link_id.
    The plan only compared ledger_link_ids, so the dry-run could not see it
    and the apply died mid-transaction (0 merges applied, rolled back).
    """

    def _collision_fixture(self):
        # Fold shape (same as FoldTests): the orphan's 1080p print is a
        # duplicate of the survivor's, so its links re-point to the
        # survivor's print. Then point the orphan link at a DIFFERENT raw
        # source row (the 720p one) while keeping its URL — the exact
        # production condition: same file URL, different ledger_link_id.
        self.add_post("site-a", "https://a.example/coll", clean_title="Collide Film", year=2021,
                      releases=[{"release_title": "Collide Film 1080p",
                                 "sources": [self._source("https://cdn.example/c1080.mkv")]},
                                {"release_title": "Collide Film 720p Unique",
                                 "origin_url": "https://a.example/coll/720p",
                                 "sources": [self._source("https://cdn.example/c720.mkv")]}])
        self.add_post("site-b", "https://b.example/coll", clean_title="Collide Film", year=2020,
                      releases=[{"release_title": "Collide Film 1080p",
                                 "sources": [self._source("https://cdn.example/c1080.mkv")]}])
        self.project()
        mis = self.work_by_key("movie:collide film:2021")
        surv = self.work_by_key("movie:collide film:2020")
        self.assertIsNotNone(mis)
        self.assertIsNotNone(surv)
        # The raw row for the orphan's unique 720p print is gone before
        # the re-projection, so the survivor never builds it: that print is
        # genuine content (re-pointed), while the 1080p print is a
        # duplicate — so one apply exercises both a re-point and a dedupe.
        self.conn.execute("DELETE FROM releases WHERE release_title = ?",
                          ("Collide Film 720p Unique",))
        self.conn.execute(dedup_fold.FOLD_JOURNAL_DDL)
        self.conn.execute(
            "INSERT INTO dedup_fold_journal (survivor_id, merged_id, survivor_work_key,"
            " merged_work_key, title, year, rule, folded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (surv["id"], mis["id"], surv["work_key"], mis["work_key"],
             "Collide Film", 2020, "year-misfile", time.time()))
        self.conn.commit()
        self.project(reset=False)
        surv_link = _row(self.conn,
                         "SELECT cl.* FROM cat_links cl JOIN cat_releases cr"
                         " ON cr.id = cl.release_id WHERE cr.work_id = ? AND cr.label = ?",
                         surv["id"], "Collide Film 1080p")
        mis_link = _row(self.conn,
                        "SELECT cl.* FROM cat_links cl JOIN cat_releases cr"
                        " ON cr.id = cl.release_id WHERE cr.work_id = ? AND cr.label = ?",
                        mis["id"], "Collide Film 1080p")
        self.assertIsNotNone(surv_link)
        self.assertIsNotNone(mis_link)
        self.assertEqual(mis_link["url"], surv_link["url"])
        other_ledger = _row(self.conn,
                            "SELECT cl.ledger_link_id FROM cat_links cl"
                            " JOIN cat_releases cr ON cr.id = cl.release_id"
                            " WHERE cr.work_id = ? AND cr.label = ?",
                            mis["id"], "Collide Film 720p Unique")
        self.assertIsNotNone(other_ledger)
        self.assertNotEqual(other_ledger["ledger_link_id"], mis_link["ledger_link_id"])
        self.conn.execute("UPDATE cat_links SET ledger_link_id = ? WHERE id = ?",
                          (other_ledger["ledger_link_id"], mis_link["id"]))
        # An evidence row on the colliding link, so the dedupe path must
        # archive and restore it too — not just the link row.
        self.conn.execute(
            "INSERT INTO cat_link_evidence (link_id, probed_at, ok, http_status)"
            " VALUES (?, ?, ?, ?)", (mis_link["id"], time.time(), 1, 200))
        self.conn.commit()
        return mis, surv, mis_link, surv_link

    def _un_dedupe(self, planned, link_id):
        """Rewrite a plan the way the pre-fix planner built it: the
        colliding link is a plain re-point (and counted as one), so the
        apply-time handling — not the planner — has to save it."""
        act = planned["actions"][0]
        link = next(l for l in act["links"] if l["id"] == link_id)
        link["disposition"] = "repoint"
        planned["totals"]["links_deduped"] = planned["totals"].get("links_deduped", 0) - 1
        planned["totals"]["links_repoint"] += 1
        return planned

    def test_plan_dedupes_colliding_link_in_advance(self):
        mis, surv, mis_link, surv_link = self._collision_fixture()
        planned = orphan_sweep.plan(self.conn, orphan_sweep.classify(self.conn, [mis["id"]]))
        self.assertEqual(len(planned["actions"]), 1)
        link = next(l for l in planned["actions"][0]["links"] if l["id"] == mis_link["id"])
        self.assertEqual(link["disposition"], "delete")
        self.assertEqual(planned["totals"].get("links_deduped", 0), 1)
        # Only the genuine 720p link re-points; the survivor does not gain
        # a second copy of a URL it already holds.
        self.assertEqual(planned["totals"]["links_repoint"], 1)

    def test_apply_dedupes_colliding_link_instead_of_failing(self):
        mis, surv, mis_link, surv_link = self._collision_fixture()
        planned = orphan_sweep.plan(self.conn, orphan_sweep.classify(self.conn, [mis["id"]]))
        self._un_dedupe(planned, mis_link["id"])
        bak = self.backup_copy()
        arch = Path(self.tmp.name) / "rollback.jsonl"
        report = orphan_sweep.apply_plan(self.conn, planned, backup_path=bak, rollback_path=arch)
        self.assertIsNone(self.work_by_key("movie:collide film:2021"))
        # The survivor kept exactly its own link (no duplicate row).
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM cat_links WHERE release_id = ?",
                              (surv_link["release_id"],)).fetchone()[0], 1)
        self.assertIsNone(_row(self.conn, "SELECT * FROM cat_links WHERE id = ?", mis_link["id"]))
        # Its evidence went with it.
        self.assertIsNone(_row(self.conn, "SELECT * FROM cat_link_evidence WHERE link_id = ?",
                               mis_link["id"]))
        self.assertEqual(report["totals"]["links_deduped"], 1)
        self.assertEqual(report["totals"]["links_repoint"], 1)
        j = _row(self.conn, "SELECT * FROM orphan_sweep_journal WHERE merged_work_id = ?",
                 mis["id"])
        self.assertIsNotNone(j)
        self.assertEqual(j["survivor_work_id"], surv["id"])

    def test_rollback_restores_deduped_link(self):
        mis, surv, mis_link, surv_link = self._collision_fixture()
        snap_mis = self.snapshot(mis["id"])
        snap_surv = self.snapshot(surv["id"])
        planned = orphan_sweep.plan(self.conn, orphan_sweep.classify(self.conn, [mis["id"]]))
        self._un_dedupe(planned, mis_link["id"])
        bak = self.backup_copy()
        arch = Path(self.tmp.name) / "rollback.jsonl"
        orphan_sweep.apply_plan(self.conn, planned, backup_path=bak, rollback_path=arch)
        self.assertIsNone(self.work_by_key("movie:collide film:2021"))
        out = orphan_sweep.rollback(self.conn, arch)
        self.assertGreater(out["restored"]["delete"], 0)
        self.assertEqual(self.snapshot(mis["id"]), snap_mis)
        self.assertEqual(self.snapshot(surv["id"]), snap_surv)
        ev = _row(self.conn, "SELECT * FROM cat_link_evidence WHERE link_id = ?", mis_link["id"])
        self.assertIsNotNone(ev)
        self.assertEqual(ev["http_status"], 200)

    def test_two_orphans_same_url_to_one_survivor(self):
        # The accumulation case: two orphans merge into one survivor, both
        # with a link to the SAME file URL under the survivor's print, and
        # the survivor does not hold that URL yet. The first link re-points
        # (adding the pair to the planned set); the second must dedupe
        # against it — without the set, the second re-point collides at
        # apply time even though the dry-run saw nothing in the live DB.
        def insert_work(key, title, year):
            cur = self.conn.execute(
                "INSERT INTO cat_works (work_key, title, year, work_type, is_18_plus,"
                " imdb_id, tmdb_id, updated_at) VALUES (?, ?, ?, 'movie', 0, NULL, NULL, ?)",
                (key, title, year, time.time()))
            return cur.lastrowid

        def insert_print(work_id):
            cur = self.conn.execute(
                "INSERT INTO cat_releases (work_id, label, source_site, origin_url,"
                " coverage_type, resolution, source_tag, codec, size_bytes, created_at)"
                " VALUES (?, 'X Film 1080p', '', '', 'whole_work', '1080p', '', 'x264',"
                " 1500000000, ?)", (work_id, time.time()))
            return cur.lastrowid

        surv = insert_work("movie:x film:2020", "X Film", 2020)
        orph_a = insert_work("movie:x film:2021", "X Film", 2021)
        orph_b = insert_work("movie:x film:2022", "X Film", 2022)
        p_surv = insert_print(surv)
        p_a = insert_print(orph_a)
        p_b = insert_print(orph_b)
        self.conn.execute(
            "INSERT INTO cat_links (release_id, work_id, ledger_link_id, url)"
            " VALUES (?, ?, ?, ?)", (p_surv, surv, 100, "https://cdn.example/surv.mkv"))
        self.conn.execute(
            "INSERT INTO cat_links (release_id, work_id, ledger_link_id, url)"
            " VALUES (?, ?, ?, ?)", (p_a, orph_a, 101, "https://cdn.example/shared.mkv"))
        self.conn.execute(
            "INSERT INTO cat_links (release_id, work_id, ledger_link_id, url)"
            " VALUES (?, ?, ?, ?)", (p_b, orph_b, 102, "https://cdn.example/shared.mkv"))
        self.conn.execute(dedup_fold.FOLD_JOURNAL_DDL)
        for orph, key in ((orph_a, "movie:x film:2021"), (orph_b, "movie:x film:2022")):
            self.conn.execute(
                "INSERT INTO dedup_fold_journal (survivor_id, merged_id, survivor_work_key,"
                " merged_work_key, title, year, rule, folded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (surv, orph, "movie:x film:2020", key, "X Film", 2020, "year-misfile",
                 time.time()))
        self.conn.commit()
        # The fixture DB is in WAL mode and this test writes only a few
        # rows, so nothing auto-checkpoints: force the WAL into the main
        # file before the backup_copy() (a raw copyfile, which cannot see
        # the -wal) or the backup would lack the cat_* tables.
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        recs = orphan_sweep.classify(self.conn, [orph_a, orph_b])
        self.assertEqual([r["class"] for r in recs], ["fold", "fold"])
        planned = orphan_sweep.plan(self.conn, recs)
        self.assertEqual(planned["totals"]["links_repoint"], 1)
        self.assertEqual(planned["totals"].get("links_deduped", 0), 1)
        report, arch = self.apply([orph_a, orph_b])
        self.assertEqual(report["totals"]["links_repoint"], 1)
        self.assertEqual(report["totals"]["links_deduped"], 1)
        # The survivor kept its own link and gained exactly one copy of
        # the shared URL (from the first orphan); the second is gone.
        urls = [r[0] for r in self.conn.execute(
            "SELECT url FROM cat_links WHERE work_id = ? ORDER BY id", (surv,))]
        self.assertEqual(urls, ["https://cdn.example/surv.mkv", "https://cdn.example/shared.mkv"])
        self.assertIsNone(self.work_by_key("movie:x film:2021"))
        self.assertIsNone(self.work_by_key("movie:x film:2022"))


if __name__ == "__main__":
    unittest.main()
