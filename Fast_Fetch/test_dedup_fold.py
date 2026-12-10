#!/usr/bin/env python3
"""Offline tests for dedup_fold.py — :memory: SQLite only.

Run from the repo root (the gate) or from the fold work directory:
    PYTHONDONTWRITEBYTECODE=1 python3 -S -B test_dedup_fold.py
with PYTHONPATH including the repo's Fast_Fetch (for works,
catalog_v2, catalog_api). No file writes, no network, no live DB.

Coverage: the rule (merges on lang/industry/cast/director/imdb/tmdb;
refuses when tied, on type mismatch, conflicting IDs, flag
disagreement, or an identity-suspect member; different years never
merge — except under the year-misfile rule, which folds an id-keyed
survivor's same-title twins across a <=2-year gap on release-year
evidence, and only when a suspect flag is explained by the fold's own
year_conflict reviews — and except under the title-variant rule,
which folds an id-keyed survivor's same-year twins whose titles are
variants of one film, grouped by the search dedupe's token-core
grouping, with no shared token required), survivor choice, transitive
components and transitive conflicts, the apply (re-pointing,
collision-safe merges for aliases/sites/seasons/episodes/parts/
segments, warm-demand summing, work_key re-keying, blank-metadata
fill, roll-ups, journal idempotency, stale-plan rejection, bridge
rebuild/invalidate, the misfile end-to-end fold and its rollback CSV,
the title-variant end-to-end fold), the verification queries, and
parity between apply_fold and the standalone fold.sql.
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

import catalog_v2
import dedup_fold
import title_clean
from dedup_fold import (MISFILE_RULE, TITLE_VARIANT_RULE, Evidence, Member,
                        _norm_title_group, _suspect_explained,
                        _title_group_ids, _title_variant_group_ids,
                        _title_variant_pair,
                        apply_fold, pair_evidence, plan_components,
                        plan_misfile_folds, plan_title_variant_folds,
                        validate_pairs, verify_fold)

try:
    import analyze_fold  # the analysis script; only in the work dir
except ImportError:  # pragma: no cover - the repo copy has no analysis
    analyze_fold = None

FOLD_SQL = Path(__file__).with_name("dedup_fold.sql")

SHARED_WARM_DEMAND_DDL = """
CREATE TABLE IF NOT EXISTS shared_warm_demand (
    day TEXT NOT NULL, hour INTEGER NOT NULL, work_id INTEGER NOT NULL,
    band TEXT NOT NULL, cold_presses INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, hour, work_id, band))
"""

WORK_LANGUAGES_DDL = """
CREATE TABLE IF NOT EXISTS cat_work_languages (
    work_id INTEGER NOT NULL, language TEXT NOT NULL,
    PRIMARY KEY (work_id, language))
"""


def fresh_db():
    """An in-memory catalog from the real DDL plus the two tables the
    projection does not own (shared_warm_demand, cat_work_languages)."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(catalog_v2.DDL)
    conn.execute(SHARED_WARM_DEMAND_DDL)
    conn.execute(WORK_LANGUAGES_DDL)
    return conn


def _columns(conn, table):
    return conn.execute("PRAGMA table_info(%s)" % table).fetchall()


def insert_row(conn, table, **values):
    """Insert a row, filling unmentioned columns with a type-appropriate
    zero value (or the column default). Returns the rowid."""
    names, params = [], []
    for _cid, name, ctype, _notnull, dflt, pk in _columns(conn, table):
        if name in values:
            names.append(name)
            params.append(values[name])
        elif pk and (ctype or "").upper() == "INTEGER":
            continue  # autoincrement
        elif dflt is not None:
            continue  # let the column default apply
        elif "INT" in (ctype or "").upper():
            names.append(name)
            params.append(0)
        elif any(t in (ctype or "").upper()
                 for t in ("REAL", "FLOA", "DOUB")):
            names.append(name)
            params.append(0.0)
        else:
            names.append(name)
            params.append("")
    conn.execute(
        "INSERT INTO %s (%s) VALUES (%s)"
        % (table, ",".join(names), ",".join("?" * len(names))), params)
    return conn.execute("SELECT last_insert_rowid()").fetchone()[0]


def add_work(conn, id, title, year, work_type="movie", languages=None,
             industry=None, imdb_id=None, tmdb_id=None, is_18_plus=0,
             identity_suspect=0, release_count=0, site_count=0, **extra):
    values = dict(id=id, work_key="wk:%d" % id, title=title, year=year,
                  work_type=work_type, languages=languages,
                  industry=industry, imdb_id=imdb_id, tmdb_id=tmdb_id,
                  is_18_plus=is_18_plus,
                  identity_suspect=identity_suspect,
                  release_count=release_count, site_count=site_count)
    values.update(extra)
    return insert_row(conn, "cat_works", **values)


def ev(work_type="movie", languages=(), industry=(), cast=(), director=(),
       imdb_id="", tmdb_id="", is_18_plus=0, identity_suspect=0):
    return Evidence(work_type=work_type,
                    languages=frozenset(languages),
                    industry=frozenset(industry),
                    cast=frozenset(cast),
                    director=frozenset(director),
                    imdb_id=imdb_id, tmdb_id=tmdb_id,
                    is_18_plus=is_18_plus,
                    identity_suspect=identity_suspect)


def mem(id, evidence, release_count=0, site_count=0):
    return Member(id, evidence, release_count, site_count)


def dump(conn, table, exclude=()):
    """All rows of a table as sorted tuples, minus excluded columns."""
    cols = [c[1] for c in _columns(conn, table) if c[1] not in exclude]
    rows = conn.execute(
        "SELECT %s FROM %s" % (", ".join(cols), table)).fetchall()
    return sorted(rows)


class TestRule(unittest.TestCase):
    def test_lang_merges(self):
        comps, held, _ = plan_components([
            mem(1, ev(languages={"hindi"}), release_count=5),
            mem(2, ev(languages={"hindi"}), release_count=2),
        ])
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0][0].id, 1)
        self.assertEqual([m.id for m in comps[0][1]], [2])
        self.assertEqual(comps[0][2], "lang")
        self.assertEqual(dict(held), {})

    def test_industry_merges(self):
        comps, _held, _ = plan_components([
            mem(1, ev(industry={"bollywood"})),
            mem(2, ev(industry={"bollywood"})),
        ])
        self.assertEqual(comps[0][2], "industry")

    def test_cast_match_is_exact_on_tokens(self):
        # pair_evidence compares normalized tokens exactly; the
        # normalization happens when Evidence is built (person_tokens),
        # not here — so unnormalized spellings do NOT match.
        comps, _held, _ = plan_components([
            mem(1, ev(cast={"shah rukh khan"})),
            mem(2, ev(cast={"Shah Rukh Khan"})),
        ])
        self.assertEqual(comps, [])

    def test_cast_merges_normalized(self):
        comps, _held, _ = plan_components([
            mem(1, ev(cast={"shah rukh khan"})),
            mem(2, ev(cast={"shah rukh khan"})),
        ])
        self.assertEqual(comps[0][2], "cast")

    def test_director_merges(self):
        comps, _held, _ = plan_components([
            mem(1, ev(director={"rajkumar hirani"})),
            mem(2, ev(director={"rajkumar hirani"})),
        ])
        self.assertEqual(comps[0][2], "director")

    def test_imdb_merges(self):
        comps, _held, _ = plan_components([
            mem(1, ev(imdb_id="tt1234567")),
            mem(2, ev(imdb_id="tt1234567")),
        ])
        self.assertEqual(comps[0][2], "imdb")

    def test_tmdb_merges(self):
        comps, _held, _ = plan_components([
            mem(1, ev(tmdb_id=550)),
            mem(2, ev(tmdb_id=550)),
        ])
        self.assertEqual(comps[0][2], "tmdb")

    def test_tied_refuses(self):
        comps, held, _ = plan_components([
            mem(1, ev(languages={"hindi"})),
            mem(2, ev(languages={"tamil"})),
        ])
        self.assertEqual(comps, [])
        self.assertEqual(dict(held), {"tied": 2})

    def test_type_mismatch_refuses(self):
        comps, held, type_pairs = plan_components([
            mem(1, ev("movie", languages={"hindi"})),
            mem(2, ev("series", languages={"hindi"})),
        ])
        self.assertEqual(comps, [])
        self.assertEqual(dict(held), {"type": 2})
        self.assertEqual(dict(type_pairs), {("movie", "series"): 1})

    def test_conflicting_imdb_refuses(self):
        comps, held, _ = plan_components([
            mem(1, ev(languages={"hindi"}, imdb_id="tt1111111")),
            mem(2, ev(languages={"hindi"}, imdb_id="tt2222222")),
        ])
        self.assertEqual(comps, [])
        self.assertEqual(dict(held), {"imdb": 2})

    def test_conflicting_tmdb_refuses(self):
        comps, held, _ = plan_components([
            mem(1, ev(languages={"hindi"}, tmdb_id=11)),
            mem(2, ev(languages={"hindi"}, tmdb_id=22)),
        ])
        self.assertEqual(comps, [])
        self.assertEqual(dict(held), {"tmdb": 2})

    def test_flag_disagreement_refuses(self):
        comps, held, _ = plan_components([
            mem(1, ev(languages={"hindi"}, is_18_plus=0)),
            mem(2, ev(languages={"hindi"}, is_18_plus=1)),
        ])
        self.assertEqual(comps, [])
        self.assertEqual(dict(held), {"flag": 2})

    def test_suspect_refuses(self):
        comps, held, _ = plan_components([
            mem(1, ev(languages={"hindi"})),
            mem(2, ev(languages={"hindi"}, identity_suspect=1)),
        ])
        self.assertEqual(comps, [])
        self.assertEqual(dict(held), {"suspect": 2})

    def test_transitive_component_folds_with_union_rule(self):
        # A-B share lang, B-C share cast, A-C share nothing: one
        # component of three, whose rule is the union of its edges.
        comps, _held, _ = plan_components([
            mem(1, ev(languages={"hindi"}), release_count=9),
            mem(2, ev(languages={"hindi"}, cast={"a b"}),
                release_count=5),
            mem(3, ev(cast={"a b"}), release_count=1),
        ])
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0][0].id, 1)
        self.assertEqual(sorted(m.id for m in comps[0][1]), [2, 3])
        self.assertEqual(comps[0][2], "cast+lang")

    def test_transitive_conflict_folds_nothing(self):
        # A-B share lang, B-C share cast, but A-C carry conflicting
        # imdb_ids: the component hides an internal conflict, so
        # nothing folds.
        comps, held, _ = plan_components([
            mem(1, ev(languages={"hindi"}, imdb_id="tt1111111")),
            mem(2, ev(languages={"hindi"}, cast={"a b"})),
            mem(3, ev(cast={"a b"}, imdb_id="tt2222222")),
        ])
        self.assertEqual(comps, [])
        self.assertEqual(dict(held), {"component-imdb": 3})

    def test_survivor_is_richest_then_lowest_id(self):
        comps, _held, _ = plan_components([
            mem(5, ev(languages={"hindi"}), release_count=2,
                site_count=9),
            mem(3, ev(languages={"hindi"}), release_count=2,
                site_count=9),
            mem(9, ev(languages={"hindi"}), release_count=1,
                site_count=99),
        ])
        self.assertEqual(comps[0][0].id, 3)  # tied richness: lowest id
        self.assertEqual(sorted(m.id for m in comps[0][1]), [5, 9])

    def test_pair_evidence_guard_beats_positive(self):
        positive, guard = pair_evidence(
            ev(languages={"hindi"}, imdb_id="tt1111111"),
            ev(languages={"hindi"}, imdb_id="tt2222222"))
        self.assertEqual(positive, frozenset())
        self.assertEqual(guard, "imdb")

    def test_language_tokens_values(self):
        cases = {
            "Hindi": {"hindi"},
            "Hindi + English": {"hindi", "english"},
            '["Hindi", "Tamil"]': {"hindi", "tamil"},
            "tel": {"telugu"},
            "Dual Audio": set(),
            "Original": set(),
            "Unknown": set(),
            None: set(),
            "": set(),
        }
        for value, expected in cases.items():
            self.assertEqual(dedup_fold.language_tokens_for(value),
                             expected, repr(value))

    def test_person_tokens(self):
        self.assertEqual(dedup_fold.person_tokens('["A B", "C D"]'),
                         {"a b", "c d"})
        self.assertEqual(dedup_fold.person_tokens("A B, C D"),
                         {"a b", "c d"})
        self.assertEqual(dedup_fold.person_tokens("[]"), set())
        self.assertEqual(dedup_fold.person_tokens("Unknown"), set())
        self.assertEqual(dedup_fold.person_tokens("  A   B  "),
                         {"a b"})
        self.assertEqual(dedup_fold.person_tokens(None), set())

    def test_industry_tokens(self):
        self.assertEqual(dedup_fold.industry_tokens("Bollywood"),
                         {"bollywood"})
        self.assertEqual(dedup_fold.industry_tokens("Unknown", "Dubbed", ""),
                         set())
        self.assertEqual(dedup_fold.industry_tokens(None), set())

    @unittest.skipIf(analyze_fold is None,
                     "analyze_fold.py not beside this test")
    def test_language_tokens_match_analysis(self):
        # The fallback parser (used only when works.py is
        # unavailable) must agree with the shared normalizer on every
        # value shape that does not need an abbreviation expansion
        # (tel -> telugu lives in works.py only).
        values = ["Hindi", "Hindi + English", '["Hindi", "Tamil"]',
                  "Dual Audio", "Original", "Unknown", "Multi",
                  "Hindi, Tamil", "Punjabi", "Bengali",
                  "[]", None, "", "Hindi+Tamil", "Tamil (Dubbed)"]
        for value in values:
            self.assertEqual(
                dedup_fold.language_tokens_for(value),
                dedup_fold._language_tokens_fallback(value),
                repr(value))

    @unittest.skipIf(analyze_fold is None,
                     "analyze_fold.py not beside this test")
    def test_analysis_uses_the_fold_rule(self):
        # Single source of truth: the analysis imports the rule.
        self.assertIs(analyze_fold.plan_group,
                      dedup_fold.plan_components)


class TestApply(unittest.TestCase):
    def setUp(self):
        self.conn = fresh_db()

    def tearDown(self):
        self.conn.close()

    def test_apply_basic_movie_fold(self):
        c = self.conn
        add_work(c, 1, "Dune", 2021, languages="English",
                 release_count=2, site_count=2)
        add_work(c, 2, "Dune", 2021, languages="English",
                 release_count=1, site_count=1)
        insert_row(c, "cat_releases", work_id=1, resolution="1080p",
                   quality_score=80, streamable_count=1)
        insert_row(c, "cat_releases", work_id=1, resolution="480p",
                   quality_score=40, downloadable_count=1)
        insert_row(c, "cat_releases", work_id=2, resolution="720p",
                   quality_score=60, streamable_count=1)
        insert_row(c, "cat_work_sites", work_id=1, source_site="a",
                   post_id=10, page_url="https://a/1")
        insert_row(c, "cat_work_sites", work_id=2, source_site="b",
                   post_id=20, page_url="https://b/2")
        before = c.execute("SELECT COUNT(*) FROM cat_works").fetchone()[0]
        stats = apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                           bridge="invalidate")
        self.assertEqual(stats["applied"], 1)
        self.assertEqual(stats["survivors"], 1)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM cat_works")
                         .fetchone()[0], before - 1)
        self.assertIsNone(c.execute("SELECT id FROM cat_works WHERE id=2")
                          .fetchone())
        releases = c.execute(
            "SELECT work_id, resolution FROM cat_releases"
            " ORDER BY resolution").fetchall()
        self.assertEqual(releases, [(1, "1080p"), (1, "480p"),
                                    (1, "720p")])
        row = c.execute(
            "SELECT release_count, episode_count, site_count,"
            " max_resolution, best_quality_score, available_stream,"
            " available_download FROM cat_works WHERE id=1").fetchone()
        self.assertEqual(row, (3, 0, 2, "1080p", 80, 1, 1))
        journal = c.execute(
            "SELECT survivor_id, merged_id, rule FROM dedup_fold_journal"
            ).fetchall()
        self.assertEqual(journal, [(1, 2, "lang")])
        id_map = c.execute(
            "SELECT kind, old_id, new_id FROM cat_id_map").fetchall()
        self.assertEqual(id_map, [("work", 2, 1)])
        self.assertEqual(verify_fold(c, [(1, 2, "lang")],
                                     works_before=before), [])

    def test_apply_fills_blank_metadata(self):
        c = self.conn
        add_work(c, 1, "Dune", 2021, synopsis="", poster_url="p1",
                 imdb_id="tt1234567", release_count=2, site_count=2)
        add_work(c, 2, "Dune", 2021, synopsis="Arrakis.",
                 poster_url="p2", imdb_id="tt1234567",
                 release_count=1, site_count=1)
        apply_fold(c, [(1, 2, "imdb")], folded_at=1000.0,
                   bridge="invalidate")
        row = c.execute(
            "SELECT synopsis, poster_url FROM cat_works WHERE id=1"
            ).fetchone()
        self.assertEqual(row, ("Arrakis.", "p1"))  # blank filled, kept kept

    def test_apply_alias_and_site_collisions(self):
        c = self.conn
        add_work(c, 1, "Dune", 2021, release_count=1)
        add_work(c, 2, "Dune", 2021, release_count=1)
        insert_row(c, "cat_work_aliases", work_id=1, alias="Dune",
                   source_site="a")
        insert_row(c, "cat_work_aliases", work_id=2, alias="Dune",
                   source_site="a")  # collides with the survivor's
        insert_row(c, "cat_work_aliases", work_id=2, alias="Dune 2",
                   source_site="b")  # does not collide
        insert_row(c, "cat_work_sites", work_id=1, source_site="a",
                   post_id=10, page_url="https://a/1")
        insert_row(c, "cat_work_sites", work_id=2, source_site="a",
                   post_id=10, page_url="https://a/1")  # collides
        insert_row(c, "cat_work_sites", work_id=2, source_site="b",
                   post_id=20, page_url="https://b/2")
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        self.assertEqual(
            sorted(c.execute("SELECT alias, source_site"
                             " FROM cat_work_aliases").fetchall()),
            [("Dune", "a"), ("Dune 2", "b")])
        self.assertEqual(
            sorted(c.execute("SELECT page_url FROM cat_work_sites")
                   .fetchall()),
            [("https://a/1",), ("https://b/2",)])

    def test_apply_season_episode_merge(self):
        c = self.conn
        add_work(c, 1, "Show", 2020, work_type="series", release_count=2)
        add_work(c, 2, "Show", 2020, work_type="series", release_count=1)
        add_work(c, 3, "Show", 2020, work_type="series", release_count=1)
        s1 = insert_row(c, "cat_seasons", work_id=1, number=1)
        s2 = insert_row(c, "cat_seasons", work_id=1, number=2)
        s3 = insert_row(c, "cat_seasons", work_id=2, number=1)
        s4 = insert_row(c, "cat_seasons", work_id=2, number=3)
        s5 = insert_row(c, "cat_seasons", work_id=3, number=1)
        e1 = insert_row(c, "cat_episodes", work_id=1, season_id=s1,
                        number=1)
        e2 = insert_row(c, "cat_episodes", work_id=1, season_id=s1,
                        number=2)
        e3 = insert_row(c, "cat_episodes", work_id=1, season_id=s2,
                        number=1)
        e4 = insert_row(c, "cat_episodes", work_id=2, season_id=s3,
                        number=2)  # collides with e2
        e5 = insert_row(c, "cat_episodes", work_id=2, season_id=s3,
                        number=3)
        e6 = insert_row(c, "cat_episodes", work_id=2, season_id=s4,
                        number=1)
        e7 = insert_row(c, "cat_episodes", work_id=3, season_id=s5,
                        number=1)  # collides with e1
        r1 = insert_row(c, "cat_releases", work_id=1, resolution="1080p")
        r2 = insert_row(c, "cat_releases", work_id=2, resolution="720p")
        r3 = insert_row(c, "cat_releases", work_id=2, resolution="480p")
        r4 = insert_row(c, "cat_releases", work_id=3, resolution="720p")
        insert_row(c, "cat_release_episodes", release_id=r1, episode_id=e2,
                   ordinal=1)
        insert_row(c, "cat_release_episodes", release_id=r2, episode_id=e4,
                   ordinal=1)
        insert_row(c, "cat_release_episodes", release_id=r3, episode_id=e5,
                   ordinal=1)
        insert_row(c, "cat_release_episodes", release_id=r4, episode_id=e7,
                   ordinal=1)
        apply_fold(c, [(1, 2, "lang"), (1, 3, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        seasons = sorted(c.execute(
            "SELECT number FROM cat_seasons WHERE work_id=1").fetchall())
        self.assertEqual(seasons, [(1,), (2,), (3,)])
        episodes = sorted(c.execute(
            "SELECT s.number, e.number FROM cat_episodes e"
            " JOIN cat_seasons s ON s.id = e.season_id"
            " WHERE e.work_id=1").fetchall())
        self.assertEqual(episodes, [(1, 1), (1, 2), (1, 3), (2, 1),
                                    (3, 1)])
        links = sorted(c.execute(
            "SELECT release_id, episode_id FROM cat_release_episodes"
            ).fetchall())
        self.assertEqual(links, [(r1, e2), (r2, e2), (r3, e5), (r4, e1)])
        self.assertEqual(verify_fold(
            c, [(1, 2, "lang"), (1, 3, "lang")]), [])

    def test_apply_parts_collision(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1)
        insert_row(c, "cat_parts", work_id=1, number=1)
        insert_row(c, "cat_parts", work_id=2, number=1)  # collides
        insert_row(c, "cat_parts", work_id=2, number=2)
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        self.assertEqual(sorted(c.execute(
            "SELECT number FROM cat_parts WHERE work_id=1").fetchall()),
            [(1,), (2,)])

    def test_apply_segments_collision(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1)
        insert_row(c, "cat_media_segments", work_id=1, season_number=-1,
                   episode_number=-1, segment_type="intro", start_ms=1000)
        insert_row(c, "cat_media_segments", work_id=2, season_number=-1,
                   episode_number=-1, segment_type="intro", start_ms=2000)
        insert_row(c, "cat_media_segments", work_id=2, season_number=-1,
                   episode_number=-1, segment_type="credits",
                   start_ms=3000)
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        rows = sorted(c.execute(
            "SELECT segment_type, start_ms FROM cat_media_segments"
            " WHERE work_id=1").fetchall())
        self.assertEqual(rows, [("credits", 3000), ("intro", 1000)])

    def test_apply_warm_demand_sums(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1)
        insert_row(c, "shared_warm_demand", day="2026-11-20", hour=10,
                   work_id=1, band="1080p", cold_presses=5)
        insert_row(c, "shared_warm_demand", day="2026-11-20", hour=10,
                   work_id=2, band="1080p", cold_presses=3)
        insert_row(c, "shared_warm_demand", day="2026-11-20", hour=10,
                   work_id=2, band="480p", cold_presses=7)
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        rows = sorted(c.execute(
            "SELECT day, hour, work_id, band, cold_presses"
            " FROM shared_warm_demand").fetchall())
        self.assertEqual(rows, [("2026-11-20", 10, 1, "1080p", 8),
                                ("2026-11-20", 10, 1, "480p", 7)])

    def test_apply_work_key_tables(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1)
        insert_row(c, "cat_offsets", work_key="wk:1", season_number=0,
                   episode_number=5, release_label="label-a",
                   offset_seconds=120)
        insert_row(c, "cat_offsets", work_key="wk:2", season_number=0,
                   episode_number=5, release_label="label-a",
                   offset_seconds=130)  # collides: dropped
        insert_row(c, "cat_offsets", work_key="wk:2", season_number=0,
                   episode_number=6, release_label="label-a",
                   offset_seconds=140)  # re-keyed
        insert_row(c, "cat_offset_votes", work_key="wk:1",
                   season_number=0, episode_number=5,
                   release_label="label-a", offset_seconds=120)
        insert_row(c, "cat_offset_votes", work_key="wk:2",
                   season_number=0, episode_number=5,
                   release_label="label-a", offset_seconds=120)  # collides
        insert_row(c, "cat_offset_votes", work_key="wk:2",
                   season_number=0, episode_number=5,
                   release_label="label-a", offset_seconds=130)  # re-keyed
        insert_row(c, "cat_entitlement_rules", work_key="wk:1",
                   release_label="label-a", model="free", region="IN")
        insert_row(c, "cat_entitlement_rules", work_key="wk:2",
                   release_label="label-a", model="premium", region="IN")
        insert_row(c, "cat_review_resolutions", kind="human",
                   work_key="wk:2", signature="sig-1", resolved_at=100.0)
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        self.assertEqual(sorted(c.execute(
            "SELECT episode_number, offset_seconds FROM cat_offsets"
            " WHERE work_key='wk:1'").fetchall()),
            [(5, 120), (6, 140)])
        self.assertEqual(c.execute(
            "SELECT COUNT(*) FROM cat_offsets WHERE work_key='wk:2'"
            ).fetchone()[0], 0)
        self.assertEqual(sorted(c.execute(
            "SELECT offset_seconds FROM cat_offset_votes"
            " WHERE work_key='wk:1'").fetchall()),
            [(120,), (130,)])
        self.assertEqual(sorted(c.execute(
            "SELECT model FROM cat_entitlement_rules"
            " WHERE work_key='wk:1'").fetchall()),
            [("free",), ("premium",)])
        self.assertEqual(c.execute(
            "SELECT work_key FROM cat_review_resolutions").fetchall(),
            [("wk:1",)])
        self.assertEqual(verify_fold(c, [(1, 2, "lang")]), [])

    def test_apply_idempotent(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1)
        insert_row(c, "cat_releases", work_id=2, resolution="720p")
        first = apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                           bridge="invalidate")
        second = apply_fold(c, [(1, 2, "lang")], folded_at=2000.0,
                            bridge="invalidate")
        self.assertEqual((first["applied"], first["skipped"]), (1, 0))
        self.assertEqual((second["applied"], second["skipped"]), (0, 1))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM cat_works")
                         .fetchone()[0], 1)
        self.assertEqual(verify_fold(c, [(1, 2, "lang")]), [])

    def test_verify_second_fold_with_prior_journal_passes(self):
        # The journal is cumulative across folds. Verifying fold B must
        # not flag fold A's journal entries: only fold B's own members
        # have to be journaled.
        c = self.conn
        add_work(c, 1, "Film A", 2020, release_count=1)
        add_work(c, 2, "Film A", 2020, release_count=1)
        insert_row(c, "cat_releases", work_id=2, resolution="720p")
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        add_work(c, 3, "Film B", 2021, release_count=1)
        add_work(c, 4, "Film B", 2021, release_count=1)
        insert_row(c, "cat_releases", work_id=4, resolution="480p")
        apply_fold(c, [(3, 4, "lang")], folded_at=2000.0,
                   bridge="invalidate")
        self.assertEqual(verify_fold(c, [(3, 4, "lang")]), [])

    def test_verify_catches_unjournaled_member(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1)
        insert_row(c, "cat_releases", work_id=2, resolution="720p")
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        c.execute("DELETE FROM dedup_fold_journal WHERE merged_id=2")
        self.assertEqual(
            verify_fold(c, [(1, 2, "lang")]),
            ["journal covers 0 of 1 merged members"])

    def test_apply_rejects_stale_pairs(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2021, release_count=1)  # different year
        with self.assertRaises(ValueError):
            apply_fold(c, [(1, 2, "lang")], bridge="invalidate")
        add_work(c, 3, "Film", 2020, work_type="series", release_count=1)
        with self.assertRaises(ValueError):
            apply_fold(c, [(1, 3, "lang")], bridge="invalidate")
        add_work(c, 4, "Film", 2020, is_18_plus=1, release_count=1)
        with self.assertRaises(ValueError):
            apply_fold(c, [(1, 4, "lang")], bridge="invalidate")
        add_work(c, 5, "Film", 2020, identity_suspect=1, release_count=1)
        with self.assertRaises(ValueError):
            apply_fold(c, [(1, 5, "lang")], bridge="invalidate")
        with self.assertRaises(ValueError):  # missing member
            apply_fold(c, [(1, 999, "lang")], bridge="invalidate")
        # Nothing was journaled by the rejected attempts.
        self.assertEqual(c.execute(
            "SELECT COUNT(*) FROM dedup_fold_journal").fetchone()[0], 0)

    def test_apply_journaled_under_different_survivor_raises(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1)
        add_work(c, 3, "Film", 2020, release_count=1)
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        with self.assertRaises(ValueError):
            apply_fold(c, [(3, 2, "lang")], bridge="invalidate")

    def test_bridge_rebuild_stamps(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, languages="Hindi", release_count=1)
        add_work(c, 2, "Film", 2020, languages="Tamil", release_count=1)
        insert_row(c, "cat_projection_meta", key="projected_at",
                   value="12345.0")
        insert_row(c, "cat_projection_meta", key="language_bridge_at",
                   value="12345.0")
        insert_row(c, "cat_work_languages", work_id=1, language="hindi")
        insert_row(c, "cat_work_languages", work_id=2, language="tamil")
        stats = apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                           bridge="rebuild")
        self.assertGreater(stats["bridge_rows"], 0)
        rows = sorted(c.execute(
            "SELECT work_id, language FROM cat_work_languages").fetchall())
        self.assertEqual(rows, [(1, "hindi")])
        stamp = c.execute(
            "SELECT value FROM cat_projection_meta"
            " WHERE key='language_bridge_at'").fetchone()
        self.assertEqual(stamp, ("12345.0",))

    def test_bridge_invalidate(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, languages="Hindi", release_count=1)
        add_work(c, 2, "Film", 2020, languages="Tamil", release_count=1)
        insert_row(c, "cat_projection_meta", key="projected_at",
                   value="12345.0")
        insert_row(c, "cat_projection_meta", key="language_bridge_at",
                   value="12345.0")
        insert_row(c, "cat_work_languages", work_id=1, language="hindi")
        insert_row(c, "cat_work_languages", work_id=2, language="tamil")
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        rows = c.execute(
            "SELECT work_id, language FROM cat_work_languages").fetchall()
        self.assertEqual(rows, [(1, "hindi")])
        self.assertIsNone(c.execute(
            "SELECT value FROM cat_projection_meta"
            " WHERE key='language_bridge_at'").fetchone())

    def test_verify_catches_orphans(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1)
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        self.assertEqual(verify_fold(c, [(1, 2, "lang")]), [])
        insert_row(c, "cat_releases", work_id=2, resolution="720p")
        problems = verify_fold(c, [(1, 2, "lang")])
        self.assertTrue(any("cat_releases" in p for p in problems),
                        problems)

    def test_verify_catches_wrong_counts(self):
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1)
        insert_row(c, "cat_releases", work_id=2, resolution="720p")
        apply_fold(c, [(1, 2, "lang")], folded_at=1000.0,
                   bridge="invalidate")
        problems = verify_fold(c, [(1, 2, "lang")], works_before=3)
        self.assertTrue(any("cat_works has" in p for p in problems),
                        problems)

    @unittest.skipIf(not FOLD_SQL.exists(), "fold.sql not written yet")
    def test_fold_sql_parity(self):
        """apply_fold and the standalone fold.sql must produce the
        same end state on the same fixture (bridge='invalidate')."""
        sql = FOLD_SQL.read_text(encoding="utf-8")
        steps = sql.split("-- BEGIN STEPS")[1].split("-- END STEPS")[0]
        pairs = [(1, 2, "lang"), (1, 3, "lang")]

        def build():
            c = fresh_db()
            add_work(c, 1, "Show", 2020, work_type="series",
                     synopsis="", poster_url="p1", release_count=2,
                     site_count=2)
            add_work(c, 2, "Show", 2020, work_type="series",
                     synopsis="A show.", poster_url="p2", release_count=1,
                     site_count=1)
            add_work(c, 3, "Show", 2020, work_type="series",
                     synopsis="", poster_url="p3", release_count=1,
                     site_count=1)
            s1 = insert_row(c, "cat_seasons", work_id=1, number=1)
            s3 = insert_row(c, "cat_seasons", work_id=2, number=1)
            s5 = insert_row(c, "cat_seasons", work_id=3, number=1)
            e1 = insert_row(c, "cat_episodes", work_id=1, season_id=s1,
                            number=1)
            e2 = insert_row(c, "cat_episodes", work_id=1, season_id=s1,
                            number=2)
            e4 = insert_row(c, "cat_episodes", work_id=2, season_id=s3,
                            number=2)
            e7 = insert_row(c, "cat_episodes", work_id=3, season_id=s5,
                            number=1)
            r1 = insert_row(c, "cat_releases", work_id=1,
                            resolution="1080p", quality_score=80,
                            streamable_count=1)
            r2 = insert_row(c, "cat_releases", work_id=2,
                            resolution="720p", quality_score=60)
            r3 = insert_row(c, "cat_releases", work_id=3,
                            resolution="480p", quality_score=40)
            insert_row(c, "cat_release_episodes", release_id=r1,
                       episode_id=e2, ordinal=1)
            insert_row(c, "cat_release_episodes", release_id=r2,
                       episode_id=e4, ordinal=1)
            insert_row(c, "cat_release_episodes", release_id=r3,
                       episode_id=e7, ordinal=1)
            insert_row(c, "cat_work_aliases", work_id=2, alias="Show",
                       source_site="a")
            insert_row(c, "cat_work_sites", work_id=2, source_site="a",
                       post_id=10, page_url="https://a/2")
            insert_row(c, "cat_media_segments", work_id=2,
                       season_number=-1, episode_number=-1,
                       segment_type="intro", start_ms=1000)
            insert_row(c, "shared_warm_demand", day="2026-11-20", hour=10,
                       work_id=2, band="1080p", cold_presses=3)
            insert_row(c, "cat_projection_meta", key="projected_at",
                       value="12345.0")
            insert_row(c, "cat_projection_meta", key="language_bridge_at",
                       value="12345.0")
            insert_row(c, "cat_work_languages", work_id=1,
                       language="hindi")
            insert_row(c, "cat_work_languages", work_id=2,
                       language="tamil")
            return c

        tables = ("cat_works", "cat_releases", "cat_work_sites",
                  "cat_work_aliases", "cat_seasons", "cat_episodes",
                  "cat_parts", "cat_release_episodes", "cat_links",
                  "cat_entitlements", "cat_review_queue",
                  "cat_media_segments", "shared_warm_demand",
                  "cat_work_languages", "cat_id_map",
                  "dedup_fold_journal", "cat_projection_meta",
                  "cat_offsets", "cat_offset_votes",
                  "cat_entitlement_rules", "cat_review_resolutions")

        a = build()
        apply_fold(a, pairs, folded_at=1000.0, bridge="invalidate")
        b = build()
        b.execute(
            "CREATE TEMP TABLE _fold_pairs ("
            " survivor_id INTEGER NOT NULL, member_id INTEGER NOT NULL,"
            " rule TEXT NOT NULL, PRIMARY KEY (member_id))")
        b.executemany(
            "INSERT INTO _fold_pairs (survivor_id, member_id, rule)"
            " VALUES (?, ?, ?)", pairs)
        b.executescript(steps)
        for table in tables:
            exclude = ()
            if table == "cat_works":
                exclude = ("updated_at",)
            if table == "dedup_fold_journal":
                exclude = ("folded_at",)
            self.assertEqual(dump(a, table, exclude),
                             dump(b, table, exclude), table)

        # The VERIFY section must come back clean on the folded DB.
        # Plain COUNT queries return exactly one row with n = 0;
        # every other query (including the GROUP BY duplicate check)
        # returns no rows at all. _fold_pairs is still present: the
        # STEPS section drops it only after VERIFY.
        verify = sql.split("-- BEGIN VERIFY")[1].split("-- END VERIFY")[0]
        checked = 0
        for raw in verify.split(";"):
            stmt = "\n".join(
                ln for ln in raw.splitlines()
                if not ln.strip().startswith("--")).strip()
            if not stmt:
                continue
            self.assertTrue(stmt.upper().startswith("SELECT"),
                            stmt[:60])
            rows = b.execute(stmt).fetchall()
            if "COUNT(*) AS n" in stmt and "GROUP BY" not in stmt:
                self.assertEqual(len(rows), 1, stmt[:60])
                self.assertEqual(rows[0][-1], 0, stmt[:60])
            else:
                self.assertEqual(rows, [], stmt[:60])
            checked += 1
        self.assertGreater(checked, 10, "VERIFY section ran")
        a.close()
        b.close()


class TestMisfileFold(unittest.TestCase):
    """The year-misfile rule (T3): an imdb-keyed survivor absorbs its
    same-title twins, including one filed under the wrong year."""

    def setUp(self):
        self.conn = fresh_db()

    def tearDown(self):
        self.conn.close()

    def build_trio(self, *, member_2026_url=None, extra_review=None,
                   member_2026_type="movie", member_2026_flag=0,
                   member_2024_imdb=None):
        """The live "My Penguin Friend" shape, at fixture scale: the
        imdb-keyed 2024 survivor, a same-year twin, and a 2026 twin
        whose own origin URL says 2024. Both twins are
        identity_suspect=1 on year_conflict reviews against each other
        and nothing else — the split's own symptom."""
        c = self.conn
        add_work(c, 6863, "My Penguin Friend", 2024, languages="Dual",
                 industry="Hollywood", imdb_id="tt8609660", tmdb_id=1159799,
                 work_key="imdb:tt8609660", release_count=32, site_count=7)
        add_work(c, 72556, "My Penguin Friend", 2024, languages="Dual",
                 industry="Hollywood", imdb_id=member_2024_imdb,
                 work_key="movie:my penguin friend:2024",
                 identity_suspect=1, release_count=21, site_count=7)
        add_work(c, 193102, "My Penguin Friend", 2026, languages="English",
                 industry="Hollywood", work_type=member_2026_type,
                 is_18_plus=member_2026_flag,
                 work_key="movie:my penguin friend:2026",
                 identity_suspect=1, release_count=3, site_count=1)
        r1 = insert_row(c, "cat_releases", work_id=6863,
                        label="My Penguin Friend (2024) 1080p",
                        origin_url="https://vegamovies.example/"
                        "my-penguin-friend-2024/",
                        resolution="1080p", quality_score=80,
                        streamable_count=1)
        r2 = insert_row(c, "cat_releases", work_id=72556,
                        label="My Penguin Friend (2024) 720p",
                        origin_url="https://ssrmovies.example/"
                        "my-penguin-friend-2024-dual-audio/",
                        resolution="720p", quality_score=60,
                        streamable_count=1)
        r3 = insert_row(c, "cat_releases", work_id=193102,
                        label="My Penguin Friend [1080p]",
                        origin_url=member_2026_url or
                        "https://moviesflix.casa/movie/"
                        "my-penguin-friend-2024-hindi-dubbed-web-dl-"
                        "300mb-480p-720p-1080p",
                        resolution="1080p", quality_score=70,
                        streamable_count=1)
        for work_id, sibling_id, sibling_key in (
                (72556, 193102, "movie:my penguin friend:2026"),
                (193102, 72556, "movie:my penguin friend:2024")):
            insert_row(c, "cat_review_queue", kind="year_conflict",
                       work_id=work_id, resolved_at=None,
                       detail=json.dumps({
                           "base": "movie:my penguin friend",
                           "sibling_work_id": sibling_id,
                           "sibling_work_key": sibling_key,
                           "years": [2024, 2026]}, sort_keys=True))
        if extra_review is not None:
            insert_row(c, "cat_review_queue", **extra_review)
        return c, (r1, r2, r3)

    def test_planner_folds_t3_trio(self):
        c, _ = self.build_trio()
        pairs, held = plan_misfile_folds(c)
        self.assertEqual(pairs, [(6863, 72556, MISFILE_RULE),
                                 (6863, 193102, MISFILE_RULE)])
        self.assertEqual(dict(held), {})

    def test_planner_refuses_release_naming_member_year(self):
        # A genuine 2026 remake files its releases under 2026: the
        # year evidence fails, so the twin stays put.
        c, _ = self.build_trio(member_2026_url=
                               "https://moviesflix.casa/movie/"
                               "my-penguin-friend-2026-hindi-dubbed/")
        pairs, held = plan_misfile_folds(c)
        self.assertEqual(pairs, [(6863, 72556, MISFILE_RULE)])
        self.assertEqual(held["year-evidence"], 1)

    def test_planner_refuses_unexplained_suspect(self):
        # A suspect flag no year_conflict explains keeps the guard up
        # for that twin — but does not poison its sibling's fold.
        c, _ = self.build_trio(extra_review={
            "kind": "external_id_conflict", "work_id": 72556,
            "resolved_at": None,
            "detail": json.dumps({"alias": "Something Else"})})
        pairs, held = plan_misfile_folds(c)
        self.assertEqual(pairs, [(6863, 193102, MISFILE_RULE)])
        self.assertEqual(held["suspect"], 1)

    def test_planner_refuses_conflicting_imdb(self):
        c, _ = self.build_trio(member_2024_imdb="tt9999999")
        pairs, held = plan_misfile_folds(c)
        self.assertEqual(pairs, [(6863, 193102, MISFILE_RULE)])
        self.assertEqual(held["imdb"], 1)

    def test_planner_refuses_different_type(self):
        c, _ = self.build_trio(member_2026_type="series")
        pairs, held = plan_misfile_folds(c)
        self.assertEqual(pairs, [(6863, 72556, MISFILE_RULE)])
        self.assertEqual(held["type"], 1)

    def test_planner_refuses_flag_disagreement(self):
        c, _ = self.build_trio(member_2026_flag=1)
        pairs, held = plan_misfile_folds(c)
        self.assertEqual(pairs, [(6863, 72556, MISFILE_RULE)])
        self.assertEqual(held["flag"], 1)

    def test_misfile_validation_allows_year_gap(self):
        c, _ = self.build_trio()
        validate_pairs(c, [(6863, 72556, MISFILE_RULE),
                           (6863, 193102, MISFILE_RULE)])
        # The same 2026 pair under the classic rule still refuses:
        # its title+year no longer match.
        with self.assertRaises(ValueError):
            validate_pairs(c, [(6863, 193102, "lang")])

    def test_apply_misfile_fold_end_to_end(self):
        c, (r1, r2, r3) = self.build_trio()
        insert_row(c, "cat_work_sites", work_id=6863, source_site="a",
                   post_id=10, page_url="https://a/1")
        insert_row(c, "cat_work_sites", work_id=6863, source_site="b",
                   post_id=11, page_url="https://b/2")
        insert_row(c, "cat_work_sites", work_id=72556, source_site="b",
                   post_id=12, page_url="https://b/2")  # collides
        insert_row(c, "cat_work_sites", work_id=72556, source_site="c",
                   post_id=13, page_url="https://c/3")
        insert_row(c, "cat_work_sites", work_id=193102, source_site="c",
                   post_id=14, page_url="https://c/3")  # collides
        for release_id in (r1, r2, r3):
            work_id = c.execute(
                "SELECT work_id FROM cat_releases WHERE id = ?",
                (release_id,)).fetchone()[0]
            insert_row(c, "cat_links", release_id=release_id,
                       work_id=work_id,
                       url="https://cdn.example/%d.mkv" % release_id)
        for work_id in (6863, 72556, 193102):
            insert_row(c, "cat_seasons", work_id=work_id, number=0)
        stats = apply_fold(c, [(6863, 72556, MISFILE_RULE),
                               (6863, 193102, MISFILE_RULE)],
                           folded_at=1000.0, bridge="invalidate")
        self.assertEqual((stats["applied"], stats["survivors"]), (2, 1))
        row = c.execute(
            "SELECT work_key, year, release_count, episode_count,"
            " site_count, max_resolution, best_quality_score,"
            " available_stream, available_download, identity_suspect,"
            " imdb_id, tmdb_id FROM cat_works WHERE id = 6863").fetchone()
        self.assertEqual(row, ("imdb:tt8609660", 2024, 3, 0, 3, "1080p",
                               80, 1, 0, 0, "tt8609660", 1159799))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM cat_works")
                         .fetchone()[0], 1)
        self.assertEqual(sorted(r[0] for r in c.execute(
            "SELECT work_id FROM cat_releases").fetchall()), [6863] * 3)
        self.assertEqual(sorted(r[0] for r in c.execute(
            "SELECT work_id FROM cat_links").fetchall()), [6863] * 3)
        self.assertEqual(c.execute(
            "SELECT work_id, number FROM cat_seasons").fetchall(),
            [(6863, 0)])
        self.assertEqual(sorted(r[0] for r in c.execute(
            "SELECT page_url FROM cat_work_sites").fetchall()),
            ["https://a/1", "https://b/2", "https://c/3"])
        journal = c.execute(
            "SELECT survivor_id, merged_id, rule FROM dedup_fold_journal"
            " ORDER BY merged_id").fetchall()
        self.assertEqual(journal, [(6863, 72556, MISFILE_RULE),
                                   (6863, 193102, MISFILE_RULE)])
        # The mooted year_conflict reviews resolved instead of
        # re-flagging the survivor.
        self.assertEqual(c.execute(
            "SELECT COUNT(*) FROM cat_review_queue"
            " WHERE resolved_at IS NULL").fetchone()[0], 0)
        self.assertEqual(verify_fold(
            c, [(6863, 72556, MISFILE_RULE),
                (6863, 193102, MISFILE_RULE)], works_before=3), [])

    def test_apply_misfile_fold_is_idempotent(self):
        c, _ = self.build_trio()
        pairs = [(6863, 72556, MISFILE_RULE), (6863, 193102, MISFILE_RULE)]
        apply_fold(c, pairs, folded_at=1000.0, bridge="invalidate")
        stats = apply_fold(c, pairs, folded_at=1001.0,
                           bridge="invalidate")
        self.assertEqual((stats["applied"], stats["skipped"]), (0, 2))

    def test_apply_misfile_fold_writes_rollback_csv(self):
        c, _ = self.build_trio()
        pairs = [(6863, 72556, MISFILE_RULE), (6863, 193102, MISFILE_RULE)]
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "fold-rollback.csv"
            stats = apply_fold(c, pairs, folded_at=1000.0,
                               bridge="invalidate", rollback_csv=csv_path)
            self.assertGreater(stats["rollback_rows"], 0)
            with csv_path.open(newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
        by_action = {}
        for row in rows:
            by_action.setdefault(row["action"], []).append(row)
        deleted = {json.loads(r["payload_json"])["work_key"]
                   for r in by_action["delete_work"]}
        self.assertEqual(deleted, {"movie:my penguin friend:2024",
                                   "movie:my penguin friend:2026"})
        self.assertEqual(
            sorted((r["table"], int(r["old_work_id"]))
                   for r in by_action["repoint"]
                   if r["table"] == "cat_releases"),
            [("cat_releases", 72556), ("cat_releases", 193102)])
        self.assertEqual(len(by_action["journal"]), 2)
        self.assertEqual(len(by_action["resolve_review"]), 2)


class TestTitleVariantFold(unittest.TestCase):
    """The title-variant rule (2-1): an imdb-keyed survivor absorbs
    its same-year twins whose titles are variants of one film."""

    def setUp(self):
        self.conn = fresh_db()

    def tearDown(self):
        self.conn.close()

    def build_quartet(self, conn=None, *, member_86648_imdb=None,
                      member_127031_type="movie", member_52_flag=0):
        """The live Doraemon 2026 shape, at fixture scale: the
        imdb-keyed survivor 3959, three same-year twins whose titles
        word the film three other ways, and the 1983 original, which
        must never fold in. Work 52 shares no language/industry/
        imdb/tmdb token with the survivor — the grouping itself is
        the evidence, so it still folds."""
        c = conn if conn is not None else self.conn
        add_work(c, 3959,
                 "Doraemon the Movie: New Nobita and the Castle of the"
                 " Undersea Devil (2026)", 2026,
                 languages="English", industry="Hollywood",
                 imdb_id="tt38201958", tmdb_id=1542261,
                 work_key="imdb:tt38201958", release_count=13, site_count=3)
        add_work(c, 52,
                 "Doraemon the Movie 2026: New Nobita and the Castle of"
                 " the Undersea Devil (2026)", 2026,
                 languages="Hindi", industry="Tollywood",
                 is_18_plus=member_52_flag,
                 work_key="movie:doraemon the movie 2026 new nobita and"
                 " the castle of the undersea devil:2026",
                 release_count=10, site_count=4)
        add_work(c, 86648,
                 "Doraemon Nobita and the New Castle of the Undersea"
                 " Devil (2026)", 2026,
                 languages="Hindi", industry="Bollywood",
                 imdb_id=member_86648_imdb,
                 work_key="movie:doraemon nobita and the new castle of"
                 " the undersea devil:2026",
                 release_count=14, site_count=5)
        add_work(c, 127031, "Doraemon the Movie (2026)", 2026,
                 languages="English", industry="Hollywood",
                 work_type=member_127031_type,
                 work_key="movie:doraemon the movie:2026",
                 release_count=15, site_count=1)
        add_work(c, 74822,
                 "Doraemon the Movie: Nobita and the Castle of the"
                 " Undersea Devil (1983)", 1983,
                 languages="English", industry="Hollywood",
                 imdb_id="tt1147509",
                 work_key="imdb:tt1147509", release_count=6, site_count=1)
        r1 = insert_row(c, "cat_releases", work_id=3959,
                        label="Doraemon the Movie (2026) 1080p",
                        origin_url="https://multimovies.example/"
                        "doraemon-2026/",
                        resolution="1080p", quality_score=80,
                        streamable_count=1)
        r2 = insert_row(c, "cat_releases", work_id=52,
                        label="Doraemon the Movie 2026 720p",
                        origin_url="https://ssrmovies.example/"
                        "doraemon-2026/",
                        resolution="720p", quality_score=60,
                        streamable_count=1)
        r3 = insert_row(c, "cat_releases", work_id=86648,
                        label="Doraemon Nobita (2026) 1080p",
                        origin_url="https://moviesflix.example/"
                        "doraemon-2026/",
                        resolution="1080p", quality_score=70,
                        streamable_count=1)
        r4 = insert_row(c, "cat_releases", work_id=127031,
                        label="Doraemon the Movie (2026) 720p",
                        origin_url="https://moviesdrive.example/"
                        "doraemon-2026/",
                        resolution="720p", quality_score=50,
                        streamable_count=1)
        return c, (r1, r2, r3, r4)

    def test_planner_folds_doraemon_quartet(self):
        c, _ = self.build_quartet()
        pairs, held = plan_title_variant_folds(c)
        self.assertEqual(pairs, [(3959, 52, TITLE_VARIANT_RULE),
                                 (3959, 86648, TITLE_VARIANT_RULE),
                                 (3959, 127031, TITLE_VARIANT_RULE)])
        self.assertEqual(dict(held), {})

    def test_planner_excludes_1983_original(self):
        # The 1983 original's core is a subset of the 2026 core, but
        # its year differs: it is not a candidate at all.
        c, _ = self.build_quartet()
        pairs, held = plan_title_variant_folds(c)
        self.assertNotIn(74822, {m for _s, m, _r in pairs})
        self.assertNotIn(74822, {s for s, _m, _r in pairs})
        self.assertEqual(dict(held), {})

    def test_planner_holds_group_on_conflicting_imdb(self):
        # A conflicting id voids the anchor: the richest twin must
        # not win it, so auto-discovery holds the whole group (an
        # explicit --pairs fold can still proceed on human review).
        c, _ = self.build_quartet(member_86648_imdb="tt9999999")
        pairs, held = plan_title_variant_folds(c)
        self.assertEqual(pairs, [])
        self.assertEqual(held["id-conflict"], 4)

    def test_planner_excludes_series_twin(self):
        # A series twin with the same title variant is excluded by
        # family at bucketing — the two families never dedupe
        # together — so it is not a candidate at all (and not counted
        # as held). The type guard in the validator is the backstop
        # for an explicit pair naming it.
        c, _ = self.build_quartet(member_127031_type="series")
        pairs, held = plan_title_variant_folds(c)
        self.assertEqual(pairs, [(3959, 52, TITLE_VARIANT_RULE),
                                 (3959, 86648, TITLE_VARIANT_RULE)])
        self.assertNotIn(127031, {m for _s, m, _r in pairs})
        self.assertEqual(dict(held), {})

    def test_planner_refuses_flag_disagreement(self):
        c, _ = self.build_quartet(member_52_flag=1)
        pairs, held = plan_title_variant_folds(c)
        self.assertEqual(pairs, [(3959, 86648, TITLE_VARIANT_RULE),
                                 (3959, 127031, TITLE_VARIANT_RULE)])
        self.assertEqual(held["flag"], 1)

    def test_planner_refuses_no_id_survivor(self):
        # Two bare-title same-year variants with no id anywhere: no
        # anchor, so nothing folds — but the Doraemon quartet still
        # does.
        c, _ = self.build_quartet()
        add_work(c, 900001, "Example Film", 2020, release_count=4)
        add_work(c, 900002, "Example Film: The Return", 2020,
                 release_count=2)
        pairs, held = plan_title_variant_folds(c)
        self.assertEqual(pairs, [(3959, 52, TITLE_VARIANT_RULE),
                                 (3959, 86648, TITLE_VARIANT_RULE),
                                 (3959, 127031, TITLE_VARIANT_RULE)])
        self.assertEqual(held["no-id-survivor"], 2)

    def test_pair_test_matches_search_grouping(self):
        # The pair test IS the search dedupe's grouping: the four
        # 2026 titles form one group_work_rows group, the 1983 title
        # its own — and _title_variant_pair agrees on every pair.
        c, _ = self.build_quartet()
        rows = {r[0]: r for r in c.execute(
            "SELECT id, title, year, work_type, release_count"
            " FROM cat_works").fetchall()}
        cols = ("id", "title", "year", "work_type", "release_count")
        by_id = {wid: dict(zip(cols, row)) for wid, row in rows.items()}

        def cand(wid):
            row = dict(by_id[wid])
            row["content_type"] = row.pop("work_type")
            row["source_count"] = 0
            return row

        groups = title_clean.group_work_rows(
            [cand(wid) for wid in (52, 3959, 86648, 127031, 74822)])
        self.assertEqual([[g["id"] for g in grp] for grp in groups],
                         [[52, 3959, 86648, 127031], [74822]])
        for member in (52, 86648, 127031):
            self.assertTrue(_title_variant_pair(by_id[3959],
                                                by_id[member]))
        self.assertFalse(_title_variant_pair(by_id[3959], by_id[74822]))
        self.assertEqual(
            _title_variant_group_ids(c, by_id[3959]),
            {52, 3959, 86648, 127031})

    def test_title_variant_validation(self):
        c, _ = self.build_quartet()
        pairs = [(3959, 52, TITLE_VARIANT_RULE),
                 (3959, 86648, TITLE_VARIANT_RULE),
                 (3959, 127031, TITLE_VARIANT_RULE)]
        validate_pairs(c, pairs)
        # The same pairs under the classic rule still refuse: the
        # titles do not match exactly.
        with self.assertRaises(ValueError):
            validate_pairs(c, [(3959, 52, "lang")])
        # And the 1983 original refuses under the variant rule: the
        # years differ.
        with self.assertRaises(ValueError):
            validate_pairs(c, [(3959, 74822, TITLE_VARIANT_RULE)])
        # And a type-mismatched pair refuses under the variant rule
        # (the planner excludes a series twin by family; the
        # validator is the backstop for an explicit pair naming it).
        c2 = fresh_db()
        try:
            self.build_quartet(c2, member_127031_type="series")
            with self.assertRaises(ValueError):
                validate_pairs(c2, [(3959, 127031, TITLE_VARIANT_RULE)])
        finally:
            c2.close()

    def test_apply_title_variant_fold_end_to_end(self):
        c, (r1, r2, r3, r4) = self.build_quartet()
        insert_row(c, "cat_work_sites", work_id=3959,
                   source_site="multimovies", post_id=38280,
                   page_url="https://multimovies.example/1")
        insert_row(c, "cat_work_sites", work_id=3959,
                   source_site="hdhub4u", post_id=38280,
                   page_url="https://hdhub4u.example/2")
        insert_row(c, "cat_work_sites", work_id=52,
                   source_site="hdhub4u", post_id=54,
                   page_url="https://hdhub4u.example/2")  # collides
        insert_row(c, "cat_work_sites", work_id=52,
                   source_site="ssrmovies", post_id=54,
                   page_url="https://ssrmovies.example/3")
        insert_row(c, "cat_work_sites", work_id=86648,
                   source_site="moviesflix", post_id=153623,
                   page_url="https://moviesflix.example/4")
        insert_row(c, "cat_work_sites", work_id=127031,
                   source_site="moviesdrive", post_id=158567,
                   page_url="https://moviesdrive.example/5")
        for release_id in (r1, r2, r3, r4):
            work_id = c.execute(
                "SELECT work_id FROM cat_releases WHERE id = ?",
                (release_id,)).fetchone()[0]
            insert_row(c, "cat_links", release_id=release_id,
                       work_id=work_id,
                       url="https://cdn.example/%d.mkv" % release_id)
        for work_id in (3959, 52, 86648, 127031):
            insert_row(c, "cat_seasons", work_id=work_id, number=0)
        stats = apply_fold(c, [(3959, 52, TITLE_VARIANT_RULE),
                               (3959, 86648, TITLE_VARIANT_RULE),
                               (3959, 127031, TITLE_VARIANT_RULE)],
                           folded_at=1000.0, bridge="invalidate")
        self.assertEqual((stats["applied"], stats["survivors"]), (3, 1))
        row = c.execute(
            "SELECT work_key, year, release_count, episode_count,"
            " site_count, max_resolution, best_quality_score,"
            " available_stream, available_download, identity_suspect,"
            " imdb_id, tmdb_id FROM cat_works WHERE id = 3959").fetchone()
        self.assertEqual(row, ("imdb:tt38201958", 2026, 4, 0, 5, "1080p",
                               80, 1, 0, 0, "tt38201958", 1542261))
        # The 1983 original survives untouched beside the survivor.
        self.assertEqual(c.execute("SELECT COUNT(*) FROM cat_works")
                         .fetchone()[0], 2)
        self.assertEqual(sorted(r[0] for r in c.execute(
            "SELECT work_id FROM cat_releases").fetchall()), [3959] * 4)
        self.assertEqual(sorted(r[0] for r in c.execute(
            "SELECT work_id FROM cat_links").fetchall()), [3959] * 4)
        self.assertEqual(c.execute(
            "SELECT work_id, number FROM cat_seasons").fetchall(),
            [(3959, 0)])
        self.assertEqual(sorted(r[0] for r in c.execute(
            "SELECT page_url FROM cat_work_sites").fetchall()),
            ["https://hdhub4u.example/2",
             "https://moviesdrive.example/5",
             "https://moviesflix.example/4",
             "https://multimovies.example/1",
             "https://ssrmovies.example/3"])
        journal = c.execute(
            "SELECT survivor_id, merged_id, rule FROM dedup_fold_journal"
            " ORDER BY merged_id").fetchall()
        self.assertEqual(journal, [(3959, 52, TITLE_VARIANT_RULE),
                                   (3959, 86648, TITLE_VARIANT_RULE),
                                   (3959, 127031, TITLE_VARIANT_RULE)])
        self.assertEqual(verify_fold(
            c, [(3959, 52, TITLE_VARIANT_RULE),
                (3959, 86648, TITLE_VARIANT_RULE),
                (3959, 127031, TITLE_VARIANT_RULE)],
            works_before=5), [])
class TestCombinedFoldFixes(unittest.TestCase):
    """The 2026-12-08 combined fix: journal keyed by work_key
    (Option A2) and the relaxed suspect guard (Option B). The tests
    pin the exact proven cases from the year-fold validation and
    stale-journal records."""

    def setUp(self):
        self.conn = fresh_db()

    def tearDown(self):
        self.conn.close()

    # -- Fix 1: the journal check compares work_keys, not ids --

    def test_stale_journal_row_does_not_block_fold(self):
        # Proven 2026-12-08 16:02 PKT: pair (87386 -> 37793) failed
        # with "already journaled under 19281" — the journal row was
        # old work "Are You There God Its Me Margaret" 2023, while
        # current work 87386 is "99 Songs" 2021. The stale row must
        # not block the pair, and the new fold supersedes it.
        c = self.conn
        add_work(c, 37793, "99 Songs", 2021, languages="Hindi",
                 industry="Bollywood", imdb_id="tt1234567",
                 work_key="imdb:tt1234567", release_count=5, site_count=2)
        add_work(c, 87386, "99 Songs", 2021, languages="Hindi",
                 industry="Bollywood", work_key="movie:99 songs:2021",
                 release_count=3, site_count=1)
        insert_row(c, "cat_releases", work_id=87386, resolution="720p")
        c.execute(dedup_fold.FOLD_JOURNAL_DDL)
        insert_row(c, "dedup_fold_journal", survivor_id=19281,
                   merged_id=87386,
                   survivor_work_key="imdb:tt9185206",
                   merged_work_key="movie:are you there god its me "
                   "margaret:2023",
                   title="Are You There God Its Me Margaret",
                   year=2023, rule="lang", folded_at=1000.0)
        stats = apply_fold(c, [(37793, 87386, "lang")], folded_at=2000.0,
                           bridge="invalidate")
        self.assertEqual((stats["applied"], stats["skipped"]), (1, 0))
        # The stale row is superseded by the new fold's row.
        row = c.execute(
            "SELECT survivor_id, merged_work_key FROM dedup_fold_journal"
            " WHERE merged_id = 87386").fetchone()
        self.assertEqual(row, (37793, "movie:99 songs:2021"))
        self.assertEqual(verify_fold(c, [(37793, 87386, "lang")]), [])

    def test_stale_row_under_same_survivor_does_not_skip(self):
        # A stale journal row under the SAME survivor id must not
        # make the fold skip: the current work was never folded —
        # only an old work that reused the id was.
        c = self.conn
        add_work(c, 37793, "99 Songs", 2021, languages="Hindi",
                 industry="Bollywood", imdb_id="tt1234567",
                 work_key="imdb:tt1234567", release_count=5, site_count=2)
        add_work(c, 87386, "99 Songs", 2021, languages="Hindi",
                 industry="Bollywood", work_key="movie:99 songs:2021",
                 release_count=3, site_count=1)
        insert_row(c, "cat_releases", work_id=87386, resolution="720p")
        c.execute(dedup_fold.FOLD_JOURNAL_DDL)
        insert_row(c, "dedup_fold_journal", survivor_id=37793,
                   merged_id=87386,
                   survivor_work_key="imdb:tt1234567",
                   merged_work_key="movie:are you there god its me "
                   "margaret:2023",
                   title="Are You There God Its Me Margaret",
                   year=2023, rule="lang", folded_at=1000.0)
        stats = apply_fold(c, [(37793, 87386, "lang")], folded_at=2000.0,
                           bridge="invalidate")
        self.assertEqual((stats["applied"], stats["skipped"]), (1, 0))

    def test_matching_key_journal_row_still_blocks(self):
        # Same work_key, different survivor: a genuine prior fold —
        # still a plan contradiction, still raises.
        c = self.conn
        add_work(c, 1, "Film", 2020, release_count=1)
        add_work(c, 2, "Film", 2020, release_count=1,
                 work_key="movie:film:2020")
        add_work(c, 3, "Film", 2020, release_count=1)
        c.execute(dedup_fold.FOLD_JOURNAL_DDL)
        insert_row(c, "dedup_fold_journal", survivor_id=1, merged_id=2,
                   survivor_work_key="wk:1",
                   merged_work_key="movie:film:2020",
                   title="Film", year=2020, rule="lang", folded_at=1000.0)
        with self.assertRaises(ValueError):
            apply_fold(c, [(3, 2, "lang")], bridge="invalidate")

    # -- Fix 2a: season-only reviews do not block --

    def _season_fixture(self, *, extra_review=None):
        c = self.conn
        add_work(c, 100, "Show", 2024, work_type="series",
                 languages="Hindi", industry="Bollywood",
                 imdb_id="tt1000000", work_key="imdb:tt1000000",
                 release_count=5, site_count=2)
        add_work(c, 200, "Show", 2024, work_type="series",
                 languages="Hindi", industry="Bollywood",
                 work_key="series:show:2024",
                 identity_suspect=1, release_count=2, site_count=1)
        insert_row(c, "cat_review_queue", kind="season_unresolved",
                   work_id=200, resolved_at=None,
                   detail=json.dumps({"season": 0}))
        if extra_review is not None:
            insert_row(c, "cat_review_queue", **extra_review)
        return c

    def test_season_only_review_does_not_block_misfile(self):
        # A member whose ONLY unresolved review is season_unresolved
        # is not an identity question: the misfile pair validates
        # and the planner proposes it (identity review §3: season
        # flags are not identity conflicts).
        c = self._season_fixture()
        validate_pairs(c, [(100, 200, MISFILE_RULE)])
        pairs, held = plan_misfile_folds(c)
        self.assertIn((100, 200, MISFILE_RULE), pairs)
        self.assertEqual(held.get("suspect", 0), 0)

    def test_season_pack_span_review_does_not_block(self):
        c = self._season_fixture()
        # Replace the season_unresolved row with a season_pack_span
        # row: same shape, same outcome.
        c.execute("DELETE FROM cat_review_queue")
        insert_row(c, "cat_review_queue",
                   kind="season_pack_span_unresolved",
                   work_id=200, resolved_at=None,
                   detail=json.dumps({"season": 1}))
        validate_pairs(c, [(100, 200, MISFILE_RULE)])

    def test_season_plus_external_id_conflict_still_blocks(self):
        # Season reviews never block, but an external_id_conflict is
        # a real identity question and still blocks.
        c = self._season_fixture(extra_review={
            "kind": "external_id_conflict", "work_id": 200,
            "resolved_at": None,
            "detail": json.dumps({"alias": "Something Else"})})
        with self.assertRaises(ValueError):
            validate_pairs(c, [(100, 200, MISFILE_RULE)])
        pairs, held = plan_misfile_folds(c)
        self.assertNotIn((100, 200, MISFILE_RULE), pairs)
        self.assertEqual(held["suspect"], 1)

    # -- Fix 2b: title-group normalization --

    def test_norm_title_group_proven_variants(self):
        # The exact variants from the 2026-12-08 validation (§2):
        # colon/dash dropped, parenthetical year, leading dot.
        cases = [
            ("Air Force Elite: Thunderbirds",
             "Air Force Elite Thunderbirds"),
            ("Avatar: Fire and Ash", "Avatar Fire and Ash"),
            ("Bhuj: The Pride of India", "Bhuj - The Pride of India"),
            ("Blind Waters", "Blind Waters (2024)"),
            ("Cano Serrado", "Cano Serrado (2018)"),
            ("Detention", "Detention (2012)"),
            ("Dog", ".dog"),
            ("Downton Abbey: The Grand Finale",
             "Downton Abbey The Grand Finale"),
        ]
        for a, b in cases:
            self.assertEqual(_norm_title_group(a), _norm_title_group(b),
                             (a, b))
        # Distinct titles stay distinct.
        self.assertNotEqual(_norm_title_group("Dog"),
                            _norm_title_group("Dog Day Afternoon"))
        self.assertNotEqual(_norm_title_group("Blind Waters"),
                            _norm_title_group("Blind Waters 2"))

    def test_year_conflict_variant_sibling_counts_as_in_group(self):
        # Proven 2026-12-08 validation §2: the member's year_conflict
        # sibling is a punctuation variant ("Air Force Elite
        # Thunderbirds" vs "Air Force Elite: Thunderbirds"). The old
        # exact-title group excluded it, so the guard blocked; the
        # normalized group includes it, so the pair validates and the
        # planner proposes it.
        c = self.conn
        add_work(c, 10, "Air Force Elite: Thunderbirds", 2025,
                 languages="English", industry="Hollywood",
                 imdb_id="tt1000010", work_key="imdb:tt1000010",
                 release_count=5, site_count=2)
        add_work(c, 20, "Air Force Elite: Thunderbirds", 2025,
                 languages="English", industry="Hollywood",
                 work_key="movie:air force elite thunderbirds:2025",
                 identity_suspect=1, release_count=2, site_count=1)
        add_work(c, 30, "Air Force Elite Thunderbirds", 2026,
                 languages="English", industry="Hollywood",
                 work_key="movie:air force elite thunderbirds:2026",
                 release_count=1, site_count=1)
        insert_row(c, "cat_review_queue", kind="year_conflict",
                   work_id=20, resolved_at=None,
                   detail=json.dumps({
                       "base": "movie:air force elite thunderbirds",
                       "sibling_work_id": 30,
                       "sibling_work_key":
                           "movie:air force elite thunderbirds:2026",
                       "years": [2025, 2026]}, sort_keys=True))
        validate_pairs(c, [(10, 20, MISFILE_RULE)])
        pairs, held = plan_misfile_folds(c)
        self.assertIn((10, 20, MISFILE_RULE), pairs)

    def test_year_conflict_outside_group_still_blocks(self):
        # A year_conflict sibling that is a DIFFERENT film (not a
        # punctuation variant) still keeps the guard up.
        c = self.conn
        add_work(c, 10, "Air Force Elite: Thunderbirds", 2025,
                 languages="English", industry="Hollywood",
                 imdb_id="tt1000010", work_key="imdb:tt1000010",
                 release_count=5, site_count=2)
        add_work(c, 20, "Air Force Elite: Thunderbirds", 2025,
                 languages="English", industry="Hollywood",
                 work_key="movie:air force elite thunderbirds:2025",
                 identity_suspect=1, release_count=2, site_count=1)
        add_work(c, 30, "Top Gun: Maverick", 2026,
                 languages="English", industry="Hollywood",
                 work_key="movie:top gun maverick:2026",
                 release_count=1, site_count=1)
        insert_row(c, "cat_review_queue", kind="year_conflict",
                   work_id=20, resolved_at=None,
                   detail=json.dumps({
                       "base": "movie:air force elite thunderbirds",
                       "sibling_work_id": 30,
                       "sibling_work_key": "movie:top gun maverick:2026",
                       "years": [2025, 2026]}, sort_keys=True))
        with self.assertRaises(ValueError):
            validate_pairs(c, [(10, 20, MISFILE_RULE)])


class TestFoldedAwaySibling(unittest.TestCase):
    """Class 1 (dedup-fold-227 plan §3): the year_conflict sibling no
    longer exists in cat_works — an earlier fold already absorbed it
    into a same-title work, and the journal proves it. The review
    refers to a work that no longer exists separately, so it is
    explained; the 5 pairs below are the exact plan rows (258 loser
    links). The negatives pin the guards: a sibling that still
    exists, a fold into a different-titled work, a stale journal row
    (key mismatch), or no journal row at all still block."""

    #: (member_id, title, year, sibling_id, sibling_year,
    #:  folded_into_id, sibling_work_key, survivor_id)
    CLASS1_PAIRS = [
        (101140, "Accused", 2025, 9758, 2023, 45825,
         "movie:accused:2023", 43675),
        (75849, "Escape Room", 2019, 91409, 2017, 53529,
         "movie:escape room:2017", 35868),
        (101433, "Hypnotic", 2021, 10461, 2023, 16735,
         "movie:hypnotic:2023", 35364),
        (96462, "Stolen", 2024, 72996, 2025, 2528,
         "movie:stolen:2025", 16431),
        (9279, "Hit Man", 2022, 10169, 2024, 16245,
         "movie:hit man:2024", 14322),
    ]

    def _class1_fixture(self, member_id, title, year, sibling_id,
                        sibling_year, folded_into_id, sibling_key,
                        survivor_id, *, journal_title=None,
                        journal_key=None, sibling_exists=False):
        """Survivor + suspect member + year_conflict review against a
        sibling that is ABSENT from cat_works, plus the journal row
        proving the sibling's earlier fold. ``journal_title`` /
        ``journal_key`` override the journal row (negative cases);
        ``sibling_exists`` keeps the sibling row (negative case)."""
        c = fresh_db()
        add_work(c, survivor_id, title, year,
                 languages="English", industry="Hollywood",
                 imdb_id="tt%07d" % survivor_id,
                 work_key="imdb:tt%07d" % survivor_id,
                 release_count=5, site_count=2)
        add_work(c, member_id, title, year,
                 languages="English", industry="Hollywood",
                 work_key="movie:%s:%d" % (title.casefold(), year),
                 identity_suspect=1, release_count=2, site_count=1)
        if sibling_exists:
            add_work(c, sibling_id, "Some Other Film", sibling_year,
                     languages="English", industry="Hollywood",
                     work_key="movie:some other film:%d" % sibling_year,
                     release_count=1, site_count=1)
        insert_row(c, "cat_review_queue", kind="year_conflict",
                   work_id=member_id, resolved_at=None,
                   detail=json.dumps({
                       "base": "movie:%s" % title.casefold(),
                       "sibling_work_id": sibling_id,
                       "sibling_work_key": sibling_key,
                       "years": sorted([year, sibling_year])},
                       sort_keys=True))
        c.execute(dedup_fold.FOLD_JOURNAL_DDL)
        insert_row(c, "dedup_fold_journal", survivor_id=folded_into_id,
                   merged_id=sibling_id,
                   survivor_work_key="wk:%d" % folded_into_id,
                   merged_work_key=(sibling_key if journal_key is None
                                    else journal_key),
                   title=(title if journal_title is None
                          else journal_title),
                   year=sibling_year, rule="lang", folded_at=1000.0)
        return c

    def test_class1_all_five_pairs_explained(self):
        # Every plan row: sibling absent + journal fold into the
        # same title -> the suspect flag is explained and the pair
        # validates (the exact gate that failed on 2026-12-10).
        for (member_id, title, year, sibling_id, sibling_year,
             folded_into_id, sibling_key, survivor_id) in \
                self.CLASS1_PAIRS:
            with self.subTest(title=title):
                c = self._class1_fixture(
                    member_id, title, year, sibling_id, sibling_year,
                    folded_into_id, sibling_key, survivor_id)
                try:
                    group_ids = _title_group_ids(c, title)
                    self.assertTrue(_suspect_explained(
                        c, member_id, group_ids))
                    validate_pairs(c, [(survivor_id, member_id,
                                        MISFILE_RULE)])
                finally:
                    c.close()

    def test_class1_apply_end_to_end(self):
        # The Accused pair folds once explained: the member is gone,
        # its link re-points to the survivor, the new journal row is
        # written. The member's review is re-pointed to the survivor
        # and stays OPEN — its sibling was folded by an EARLIER fold,
        # not this one, so _resolve_folded_year_conflicts leaves it
        # (the roll-up re-flags the survivor identity_suspect=1).
        # That is a known follow-up, not a blocker: the review is
        # still explained for any future fold by the new rule.
        (member_id, title, year, sibling_id, sibling_year,
         folded_into_id, sibling_key, survivor_id) = self.CLASS1_PAIRS[0]
        c = self._class1_fixture(
            member_id, title, year, sibling_id, sibling_year,
            folded_into_id, sibling_key, survivor_id)
        try:
            release_id = insert_row(
                c, "cat_releases", work_id=member_id,
                label="Accused (2025) 720p",
                origin_url="https://example.invalid/accused-2025/",
                resolution="720p", quality_score=60, streamable_count=1)
            insert_row(c, "cat_links", release_id=release_id,
                       work_id=member_id,
                       url="https://cdn.example/accused.mkv")
            stats = apply_fold(c, [(survivor_id, member_id,
                                    MISFILE_RULE)],
                               folded_at=2000.0, bridge="invalidate")
            self.assertEqual((stats["applied"], stats["skipped"]),
                             (1, 0))
            self.assertEqual(c.execute(
                "SELECT COUNT(*) FROM cat_works").fetchone()[0], 1)
            self.assertEqual(c.execute(
                "SELECT work_id FROM cat_links").fetchone()[0],
                survivor_id)
            self.assertEqual(c.execute(
                "SELECT work_id, resolved_at FROM cat_review_queue")
                .fetchone(), (survivor_id, None))
            self.assertEqual(c.execute(
                "SELECT identity_suspect FROM cat_works WHERE id = ?",
                (survivor_id,)).fetchone()[0], 1)
            self.assertEqual(verify_fold(
                c, [(survivor_id, member_id, MISFILE_RULE)],
                works_before=2), [])
        finally:
            c.close()

    def test_sibling_still_exists_still_blocks(self):
        # The folded-away branch never fires while the sibling row
        # is still in cat_works — even with a journal row for it
        # (here a different-titled sibling, the Class 2 shape).
        c = self._class1_fixture(
            101140, "Accused", 2025, 9758, 2023, 45825,
            "movie:accused:2023", 43675, sibling_exists=True)
        try:
            with self.assertRaises(ValueError):
                validate_pairs(c, [(43675, 101140, MISFILE_RULE)])
        finally:
            c.close()

    def test_fold_into_different_title_still_blocks(self):
        # Sibling absent and journaled — but folded into a
        # different-titled work, so the review is a live identity
        # question, not a stale pointer.
        c = self._class1_fixture(
            101140, "Accused", 2025, 9758, 2023, 45825,
            "movie:accused:2023", 43675,
            journal_title="Some Other Film")
        try:
            with self.assertRaises(ValueError):
                validate_pairs(c, [(43675, 101140, MISFILE_RULE)])
        finally:
            c.close()

    def test_stale_journal_key_mismatch_still_blocks(self):
        # Sibling absent, journal row present — but its
        # merged_work_key is not the work the review names: ids are
        # reassigned on rebuild, so this row is a stale record for a
        # different work that reused the id.
        c = self._class1_fixture(
            101140, "Accused", 2025, 9758, 2023, 45825,
            "movie:accused:2023", 43675,
            journal_key="movie:some other film:2023")
        try:
            with self.assertRaises(ValueError):
                validate_pairs(c, [(43675, 101140, MISFILE_RULE)])
        finally:
            c.close()

    def test_folded_away_sibling_without_journal_still_blocks(self):
        # Sibling absent but NO journal row: a work that merely
        # vanished proves nothing about where it went.
        c = self._class1_fixture(
            101140, "Accused", 2025, 9758, 2023, 45825,
            "movie:accused:2023", 43675)
        try:
            c.execute("DELETE FROM dedup_fold_journal")
            with self.assertRaises(ValueError):
                validate_pairs(c, [(43675, 101140, MISFILE_RULE)])
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
