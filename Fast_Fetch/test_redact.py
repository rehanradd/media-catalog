#!/usr/bin/env python3
"""Provenance-suppression tests for the public edge (`redact.py` + `viewer.py`).

Three kinds of guarantee, because one alone is not enough:

* **Structural** — for every public response, no key name from
  ``redact.PROVENANCE`` survives anywhere in the tree. This is an invariant, not
  a search: a new ledger column that nobody reviewed is invisible by construction.
* **Sentinel** — a value can escape under a renamed key, so every public body
  (JSON, M3U, dashboard HTML) is also text-scanned for the site slugs and hoster
  names we planted in the fixture.
* **Zero data loss** — the same fixture must leave the ledger untouched and still
  resolve a playable URL, and the operator port must still see everything. Hiding
  provenance from a client may never mean losing it from the record.

Plus the two mechanisms the plan depends on: opaque handles (round-trip and
tamper) and the rate-limit buckets.

Offline and stdlib-only: both servers run on loopback with ephemeral ports and
``RADD_SKIP_LIVE_ENRICH=1`` keeps the ingest path off the network.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("RADD_SKIP_LIVE_ENRICH", "1")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import api_v2               # noqa: E402
import catalog_api          # noqa: E402
import catalog_v2           # noqa: E402
import current_hosts        # noqa: E402
import fast_fetch           # noqa: E402
import current_hosts        # noqa: E402
import redact               # noqa: E402
import resolved_cache       # noqa: E402
import title_clean          # noqa: E402
import viewer               # noqa: E402


def _tamper_middle(value):
    """Flip one middle character of an unpadded base64url token.

    The tail of an unpadded base64url string can carry unused low bits, so
    changing the last character(s) is occasionally a no-op on decode: the
    tampered string decodes to the same bytes and a test that expects
    rejection passes (or fails) for the wrong reason. A middle character
    always encodes real payload bits, so flipping it always changes the
    decoded value. The assert makes a no-op tamper fail loudly instead of
    letting the rejection below prove nothing.
    """
    mid = len(value) // 2
    replacement = "A" if value[mid] != "A" else "B"
    tampered = value[:mid] + replacement + value[mid + 1:]
    assert redact._unb64(tampered) != redact._unb64(value), (
        "tamper did not change the decoded value")
    return tampered


def setUpModule():
    """Branch 2: ``record_resolved_cache`` now probes the URL at bank
    time. This suite presses through a live in-process server that
    banks fixture URLs, so the probe is faked as passing — the refusal
    itself is proven by ``test_resolved_cache.TestBankRefusesNonMedia``.
    Without this, the bank probe does live network calls to fixture
    hosts inside the request handler and the 10 s test timeouts fire."""
    global _probe_patcher
    _probe_patcher = patch.object(
        resolved_cache, "_media_probe", return_value=(True, None))
    _probe_patcher.start()


def tearDownModule():
    _probe_patcher.stop()

#: What we plant, and therefore what must never be found in a public body.
SENTINELS = (
    "vegamovies", "pixeldrain", "hubcloud", "hdhub4u", "vegadrive",
    "gamerxyt", "direct-cloud", "greenmotors",
)

#: The operator port is fail-closed: every route on it now answers 401 without a
#: bearer token, because loopback is a boundary and not a credential. An HTTP test
#: that means to *be* the operator has to say so, which is the honest version of
#: the old fixture's silent assumption that reaching the socket was enough.
OPERATOR_TOKEN = "redact-suite-operator-credential"
TOKEN_ENV = "RADD_ADMIN_TOKEN"

#: Where the public handler writes the operator's playback counters. It counts at
#: `accounts_api.state_db()`, which is the production ledger unless a test says
#: otherwise — measured: an unpatched run of this suite put 42 `playback_start`
#: rows into `/home/ubuntu/radd-stream-data/user_state.db`. A test that writes into
#: the numbers it is supposed to be protecting is not a test.
STATE_DB_ENV = "RADD_USER_STATE_DB"


def media(site, url, *, title=None, clean_title="Example Film", year=2024,
          quality="1080p", source_name="⚡ PixelDrain [Direct CDN]", service="pixeldrain",
          final_url="https://pixeldrain.com/u/AbCdEf12", poster=None, adult=0,
          release_title=None):
    """One ingest payload in exactly the shape a scraper hands the ledger."""
    title = title or f"{clean_title} ({year}) {quality} [2.4GB] – {site}"
    return {
        "url": url,
        "slug": url.rstrip("/").split("/")[-1],
        "title": title,
        "clean_title": clean_title,
        "year": year,
        "content_type": "movie",
        "seasons": None,
        "poster_url": poster,
        "backdrop_urls": None,
        "imdb_rating": 7.1,
        "genres": json.dumps(["Action"]),
        "synopsis": f"A film seen on {site}.",
        "is_18_plus": adult,
        "is_animated": 0,
        "source_site": site,
        "industry": "Hollywood",
        "country": "USA",
        "language": "English",
        "canonical_key": fast_fetch.generate_canonical_key(clean_title, year),
        "tmdb_id": None,
        "imdb_id": None,
        "releases": [{
            "release_title": release_title or f"{clean_title} ({year}) {quality} {service}",
            "quality": quality,
            "codec": "x264",
            "size": "2.4GB",
            "languages": "English",
            "season": None,
            "episode": None,
            "intermediate_url": f"https://{site}.example/release",
            "sources": [{
                "source_name": source_name,
                "service": service,
                "resource_id": f"{site}-res-1",
                "source_url": f"https://{site}.example/dl/1",
                "final_url": final_url,
                "is_temporary": 0,
            }],
        }],
    }


def _cleanup_temp_dir(temp_dir, attempts=5, delay=0.2):
    """Retry TemporaryDirectory.cleanup past a mid-rmtree daemon.

    A server daemon thread can still hold a file inside the temp dir
    when tearDown runs, so shutil.rmtree fails with "Directory not
    empty" (Errno 39). The dir is empty a moment later; retrying a few
    times with a short sleep outlasts the daemon instead of failing
    the test on cleanup. Same pattern as the argon lane's retry for
    the other tearDown path (2026-12-09): the race recurred on this
    shared tearDown (runs 48291479216 + 48298447753, both PublicEdgeHttpTests
    via line 1738 -> line 206), so the retry lives here, where every
    FixtureMixin subclass benefits.
    """
    for attempt in range(attempts):
        try:
            temp_dir.cleanup()
            return
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


class FixtureMixin(unittest.TestCase):
    """A temp ledger with three attributed posts (one adult), projected into v2 too."""

    def make_ledger(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "redact.db"
        self.patches = [
            patch.object(fast_fetch, "DB_PATH", self.db_path),
            patch.object(fast_fetch, "fetch_cinemeta_metadata", return_value=None),
            patch.object(viewer, "DB_PATH", self.db_path),
            # Stage-1 probes the fixture's fake pixeldrain link, and no
            # real probe can pass an invented example link. Stub the probe
            # to a passing file verdict so this suite keeps testing what
            # it owns — that handles work and leak nothing — while real
            # probe behaviour is covered by test_resolver_stage1.py.
            patch.object(current_hosts, "probe_media", return_value={
                "ok": True, "kind": "file", "mime": "video/mp4",
                "size": 123456, "resumable": True, "renditions": [],
                "failure": None}),
        ]
        for p in self.patches:
            p.start()
        fast_fetch.init_db()
        self.post_id = fast_fetch.save_scraped_data(
            media("vegamovies", "https://vegamovies.example/example-film/"))
        self.second_id = fast_fetch.save_scraped_data(
            media("hdhub4u", "https://hdhub4u.example/example-film-hd/",
                  quality="720p", service="hubcloud", source_name="HubCloud Link",
                  # `pixel.` is HubCloud's byte server; a bare `/drive/` host is a
                  # landing page and is refused by the resolver on purpose.
                  final_url="https://pixel.hubcloud.foo/drive/xyz",
                  poster="https://img.hdhub4u.example/poster.jpg"))
        self.adult_id = fast_fetch.save_scraped_data(
            media("gamerxyt", "https://gamerxyt.example/adult-title/",
                  clean_title="Adult Diary", source_name="Gamerxyt Mirror",
                  service="gamerxyt", final_url="https://gamerxyt.click/f/9",
                  adult=1))
        viewer._ensure_schema()
        os.environ["RADD_STREAM_SECRET"] = "test-secret-for-redact-suite"
        self.addCleanup(os.environ.pop, "RADD_STREAM_SECRET", None)
        self.addCleanup(setattr, viewer, "_SIGNING_SECRET", None)
        viewer._SIGNING_SECRET = None
        self.addCleanup(lambda: redact.limiter._buckets.clear())

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        _cleanup_temp_dir(self.temp_dir)

    # -- ledger readers (never the public surface) --------------------------- #
    def one(self, sql, params=()):
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(sql, params).fetchone()

    def source_id(self, post_id):
        return self.one("SELECT s.id FROM download_sources s "
                        "JOIN releases r ON r.id = s.release_id WHERE r.post_id = ?",
                        (post_id,))["id"]


# ── 1. redact.py, in isolation ───────────────────────────────────────────────

class ProjectionTests(FixtureMixin):
    def setUp(self):
        self.make_ledger()

    def test_project_denies_any_key_not_named_in_the_view(self):
        row = dict(self.one(
            "SELECT s.* FROM download_sources s JOIN releases r ON r.id = s.release_id "
            "WHERE r.post_id = ?", (self.post_id,)))
        view = redact.project(row, "link")
        self.assertTrue(row, "the fixture row itself must still carry everything")
        for key in redact.PROVENANCE:
            self.assertNotIn(key, view)
        # New columns are invisible until someone publishes them on purpose.
        self.assertNotIn("brand_new_column", redact.project(
            {**row, "brand_new_column": "hubcloud"}, "link"))

    def test_cast_names_is_detail_only(self):
        # The cast list is a person's name, not provenance: the detail view
        # publishes it (the app's cast row reads it there), while the list
        # row never renders cast and must not carry the bytes.
        row = {
            "id": 1, "clean_title": "Film One", "title": "Film One (2024)",
            "cast_names": "Shah Rukh Khan, Kajol",
        }
        self.assertEqual(
            redact.project(row, "post_detail")["cast_names"],
            "Shah Rukh Khan, Kajol")
        self.assertNotIn("cast_names", redact.project(row, "post_brief"))

    def test_ladder_link_keeps_the_measured_mime_type(self):
        # Session 71: the detail screen's honest source row reads Instant
        # Stream vs Direct File off the winner copy's probe-measured mime.
        view = redact.project(
            {"stream_id": "lh-1",
             "play_url": "http://our.box/api/v1/stream?id=lh-1",
             "kind": "direct", "playable": True, "status": "active",
             "mime_type": "application/vnd.apple.mpegurl",
             "source_site": "vegamovies"},
            "ladder_link")
        self.assertEqual(view["mime_type"], "application/vnd.apple.mpegurl")
        self.assertNotIn("source_site", view)

    def test_project_refuses_to_publish_a_view_that_names_provenance(self):
        """An allowlist typo must fail loudly, not leak quietly."""
        original = redact.VIEWS["link"]
        redact.VIEWS["link"] = frozenset(original | {"source_site"})
        try:
            with self.assertRaises(redact.ProjectionError):
                redact.project({"id": 1, "source_site": "vegamovies"}, "link")
        finally:
            redact.VIEWS["link"] = original

    def test_scrub_removes_nested_provenance_and_never_mutates_input(self):
        tree = {"work": {"title": "Dune – VegaMovies", "sites": [{"page_url": "https://x"}]},
                "prints": [{"label": "1080p WEB-DL hubcloud", "url": "https://hdhub4u/a"}]}
        kept = json.dumps(tree, sort_keys=True)
        clean = redact.scrub(tree)
        self.assertEqual(json.dumps(tree, sort_keys=True), kept, "scrub must copy")
        self.assertNotIn("sites", clean["work"])
        self.assertNotIn("page_url", json.dumps(clean))
        self.assertNotIn("url", clean["prints"][0])
        self.assertNotIn("vegamovies", clean["work"]["title"].lower())
        self.assertNotIn("hubcloud", clean["prints"][0]["label"].lower())

    def test_scrub_text_uses_the_curated_vocabulary_only(self):
        redact.set_needles({"vegamovies", "pixeldrain"}, {"vegamovies"})
        self.addCleanup(redact.set_needles, redact.BASE_NEEDLES, redact.BASE_NEEDLES)
        # A detection needle never rewrites text: only the text vocabulary does.
        self.assertEqual(redact.scrub_text("My Pixeldrain Story"), "My Pixeldrain Story")
        self.assertEqual(redact.scrub_text("Dune – VegaMovies"), "Dune")

    def test_scrub_text_memoizes_repeated_titles_and_follows_vocabulary_changes(self):
        # 2026-11-15, One Piece detail 504: a 9,480-release pack post repeats
        # the same long title thousands of times through scrub_text, and the
        # needle scan ran once per call (4.27M .lower() calls, 17 s of a 22 s
        # fetch). Results are memoized per input string — but the memo belongs
        # to the vocabulary: swapping needles must change the answer (both
        # ways — a new needle works, an old one stops), and restoring the
        # baseline must bring the old answer back.
        title = ("Download One Piece: East Blue (Season 1) Complete MulTi Audio "
                 "{Hindi-English-Japanese} Anime WEB-Series 1080p - 720p WEB-DL "
                 "VegaMovies")
        # The brand is a bare word here on purpose: a "| Vegamovies.is" tail
        # is dropped by the domain-shape rules whatever the vocabulary says,
        # so only the bare word proves the needle list is what removed it.
        redact.set_needles(redact.BASE_NEEDLES, redact.BASE_NEEDLES)
        self.addCleanup(redact.set_needles, redact.BASE_NEEDLES, redact.BASE_NEEDLES)
        first = redact.scrub_text(title)
        self.assertNotIn("vegamovies", first.lower())
        for _ in range(200):
            self.assertEqual(redact.scrub_text(title), first)
        redact.set_needles({"rogmovies"}, {"rogmovies"})
        self.assertIn("vegamovies", redact.scrub_text(title).lower())
        self.assertEqual(redact.scrub_text("Dune – Rogmovies"), "Dune")
        redact.set_needles(redact.BASE_NEEDLES, redact.BASE_NEEDLES)
        self.assertEqual(redact.scrub_text(title), first)

    def test_scrub_text_keeps_honest_labels_intact(self):
        redact.set_needles(redact.site_needles(), redact.site_text_needles())
        for text in ("Example Film (2024) 1080p WEB-DL - Part 2",
                     "{Hindi – Amazon Prime} Example Film 720p",
                     "Example Film [470MB] x265 HEVC 10-bit",
                     "Example Film S01E03 480p CAM"):
            self.assertEqual(redact.scrub_text(text), text,
                             "cleaning must not eat the useful half of a title")

    def test_scrub_text_keeps_castle_even_when_the_site_slug_is_a_needle(self):
        # Screenshot pass 2 (2026-11-30): "castle" is a scraper site slug AND
        # a plain English word in 133 posts' clean_title. The live API served
        # post 54 as "Doraemon the Movie 2026: New Nobita and the of the
        # Undersea Devil" — the site-text needles carried "castle" and the
        # scrub dropped it mid-title. It is a GENERIC_TOKEN now, so even the
        # live ledger's vocabulary leaves the word alone.
        redact.set_needles({"vegamovies", "castle"}, {"vegamovies", "castle"})
        self.addCleanup(redact.set_needles, redact.BASE_NEEDLES, redact.BASE_NEEDLES)
        self.assertEqual(
            redact.scrub_text(
                "Doraemon the Movie 2026: New Nobita and the Castle of the "
                "Undersea Devil"),
            "Doraemon the Movie 2026: New Nobita and the Castle of the "
            "Undersea Devil")
        self.assertEqual(
            redact.scrub_text(
                "Doraemon Nobita and the New Castle of the Undersea Devil "
                "enjoy the full movie"),
            "Doraemon Nobita and the New Castle of the Undersea Devil "
            "enjoy the full movie")

    def test_trailing_domain_suffix_is_dropped_even_for_an_unknown_site(self):
        redact.set_needles(redact.site_needles(), redact.site_text_needles())
        for suffix in ("somebrand.click", "a-new-mirror.fit", "unknown.site"):
            out = redact.scrub_text(f"Example Film (2024) 1080p – {suffix}")
            self.assertTrue(out.startswith("Example Film"), out)
            self.assertNotIn("somebrand", out)
            self.assertNotIn("new-mirror", out)
            self.assertNotIn("unknown", out)

    def test_public_label_is_built_from_structured_columns_only(self):
        label = redact.public_label({"quality": "1080p", "codec": "x264", "size": "2.4GB",
                                     "languages": "Hindi English", "season": 1,
                                     "episode": 3, "release_title": "Dune – VegaMovies"})
        self.assertIn("1080p", label)
        self.assertIn("2.4GB", label)
        for needle in SENTINELS:
            self.assertNotIn(needle, label.lower())

    def test_adult_clause_is_the_one_predicate(self):
        self.assertEqual(redact.adult_clause("posts"),
                         "(posts.is_18_plus IS NULL OR posts.is_18_plus = 0)")

    def test_work_clause_adds_the_denylist_leg(self):
        """G1.1: the work-level predicate is the flag rule plus the denylist
        leg — the one string `api_v2.adult_scope` and
        `catalog_api._adult_clause` both return."""
        self.assertEqual(
            redact.adult_work_clause("w"),
            "((w.is_18_plus IS NULL OR w.is_18_plus = 0)"
            " AND w.id NOT IN (SELECT work_id FROM adult_denylist))")
        self.assertEqual(api_v2.adult_scope("w"), redact.adult_work_clause("w"))
        self.assertEqual(catalog_api._adult_clause("w"),
                         redact.adult_work_clause("w"))

    def test_posts_clause_never_carries_the_denylist_leg(self):
        """The regression guard for the `adult_clause` trap: post ids != work
        ids, so a denylist leg on the posts predicate would hide posts whose
        post id happens to equal a denylisted work id — and would change the
        projector, which must KEEP denylisted works, flagged."""
        self.assertNotIn("adult_denylist", redact.adult_clause("posts"))
        self.assertNotIn("adult_denylist", redact.adult_clause("p"))

    def test_posts_path_never_hides_a_row_whose_id_matches_a_denylisted_work(self):
        # A post whose id equals a denylisted work id stays listed on the
        # posts path (`viewer.api_v1_get_posts` reads `adult_clause("posts")`);
        # the same id as a WORK is hidden by `adult_work_clause`.
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, "
                         "title TEXT, is_18_plus INTEGER DEFAULT 0)")
            conn.execute("CREATE TABLE cat_works (id INTEGER PRIMARY KEY, "
                         "title TEXT, is_18_plus INTEGER DEFAULT 0)")
            conn.execute("CREATE TABLE adult_denylist (work_id INTEGER PRIMARY KEY, "
                         "source TEXT, decided_at TEXT)")
            conn.execute("INSERT INTO posts VALUES (7, 'Dune Protocol', 0)")
            conn.execute("INSERT INTO cat_works VALUES (7, 'Dune Protocol', 0)")
            conn.execute("INSERT INTO adult_denylist VALUES "
                         "(7, 'g11-derivation-20261205', '2026-12-05T23:30:00+05:00')")
            conn.commit()
            shown = [r[0] for r in conn.execute(
                f"SELECT id FROM posts WHERE {redact.adult_clause('posts')} "
                f"ORDER BY id")]
            self.assertEqual(shown, [7])
            shown = [r[0] for r in conn.execute(
                f"SELECT id FROM cat_works w WHERE {redact.adult_work_clause('w')} "
                f"ORDER BY id")]
            self.assertEqual(shown, [])
            conn.close()
        finally:
            os.unlink(path)

    def test_feed_sql_hides_a_flagged_row_and_keeps_a_workless_one(self):
        # 2026-11-30 home leak: the Home feed reads posts directly
        # (viewer.api_v1_get_posts), so the posts flag alone guards it —
        # including for work-less rows, which no cat_works roll-up can see
        # (514 work-less posts on the live ledger, 101 of them adult-pattern).
        # This temp DB has no cat_works table at all: the predicate needs no
        # work row to hide a flagged post, and flagging the row is the fix.
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, "
                         "title TEXT, is_18_plus INTEGER DEFAULT 0)")
            conn.execute("INSERT INTO posts VALUES "
                         "(462059, 'Personal Checkup OopsFamily', 0)")
            conn.execute("INSERT INTO posts VALUES "
                         "(10341, 'The Devil Inside ULLU', 1)")
            conn.execute("INSERT INTO posts VALUES (462063, 'Ex Darlings', 0)")
            conn.commit()
            shown = [r[0] for r in conn.execute(
                f"SELECT id FROM posts WHERE {redact.adult_clause('posts')} "
                f"ORDER BY id")]
            self.assertEqual(shown, [462059, 462063])
            conn.execute("UPDATE posts SET is_18_plus = 1 WHERE id = 462059")
            shown = [r[0] for r in conn.execute(
                f"SELECT id FROM posts WHERE {redact.adult_clause('posts')} "
                f"ORDER BY id")]
            self.assertEqual(shown, [462063])
            conn.close()
        finally:
            os.unlink(path)


    # ── G1.2: the cross-key residual on the v1 posts path ───────────────
    # The 2,407 public posts folded into flagged works stay exposed on
    # `/api/v1/posts` under `adult_clause` alone: the denylist is
    # work-level and a post-level flag cannot see it. `adult_post_clause`
    # closes it through the projection's work→post map. These tests pin
    # the clause itself; the viewer tests below pin the two serving paths.

    def _residual_db(self):
        """A temp DB: one residual post per covering mechanism, one clean
        control, one id-coincidence trap. Returns the path."""
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, "
                     "title TEXT, is_18_plus INTEGER DEFAULT 0)")
        conn.execute("CREATE TABLE cat_works (id INTEGER PRIMARY KEY, "
                     "title TEXT, is_18_plus INTEGER DEFAULT 0)")
        conn.execute("CREATE TABLE cat_work_sites (work_id INTEGER, "
                     "post_id INTEGER, PRIMARY KEY (work_id, post_id))")
        conn.execute("CREATE INDEX idx_cat_work_sites_post "
                     "ON cat_work_sites(post_id)")
        conn.execute("CREATE TABLE adult_denylist (work_id INTEGER PRIMARY KEY, "
                     "source TEXT, decided_at TEXT)")
        # 11: unflagged post folded into a FLAGGED work (flagged-source leg).
        # 12: unflagged post folded into a DENYLISTED work (denylist leg).
        # 13: unflagged post folded into a CLEAN work (must stay visible).
        # 14: unflagged post with NO work mapping (own flag only).
        # 15: flagged post (own flag hides it, whatever the fold says).
        # 16: unflagged post whose id equals denylisted work 12's id in the
        #     works table — but with NO fold mapping: the id coincidence
        #     must not hide it.
        conn.execute("INSERT INTO posts VALUES (11, 'Residual One', 0)")
        conn.execute("INSERT INTO posts VALUES (12, 'Residual Two', 0)")
        conn.execute("INSERT INTO posts VALUES (13, 'Clean Film', 0)")
        conn.execute("INSERT INTO posts VALUES (14, 'Workless Film', 0)")
        conn.execute("INSERT INTO posts VALUES (15, 'Flagged Film', 1)")
        conn.execute("INSERT INTO posts VALUES (16, 'Coincidence Film', 0)")
        conn.execute("INSERT INTO cat_works VALUES (91, 'Flagged Work', 1)")
        conn.execute("INSERT INTO cat_works VALUES (12, 'Denylisted Work', 0)")
        conn.execute("INSERT INTO cat_works VALUES (93, 'Clean Work', 0)")
        conn.execute("INSERT INTO adult_denylist VALUES "
                     "(12, 'g11-derivation-20261205', '2026-12-05T23:30:00+05:00')")
        conn.execute("INSERT INTO cat_work_sites VALUES (91, 11)")
        conn.execute("INSERT INTO cat_work_sites VALUES (12, 12)")
        conn.execute("INSERT INTO cat_work_sites VALUES (93, 13)")
        conn.commit()
        conn.close()
        return path

    def _shown_posts(self, path, clause_fn):
        conn = sqlite3.connect(path)
        try:
            return [r[0] for r in conn.execute(
                f"SELECT id FROM posts p WHERE {clause_fn} ORDER BY id")]
        finally:
            conn.close()

    def test_post_clause_hides_both_residual_legs_and_keeps_the_rest(self):
        path = self._residual_db()
        try:
            # The gap, shown first: the flag-only predicate serves both
            # residual posts (11, 12) — this is the G1.2 exposure.
            self.assertEqual(
                self._shown_posts(path, redact.adult_clause("p")),
                [11, 12, 13, 14, 16])
            # The fold leg closes it: 11 (flagged work) and 12 (denylisted
            # work) go; the clean, workless and coincidence posts stay.
            self.assertEqual(
                self._shown_posts(path, redact.adult_post_clause("p")),
                [13, 14, 16])
        finally:
            os.unlink(path)

    def test_post_clause_is_most_restrictive_wins(self):
        # A post folded into a clean work AND a flagged work is hidden:
        # one non-public fold is enough, whatever the other fold says.
        path = self._residual_db()
        try:
            conn = sqlite3.connect(path)
            conn.execute("INSERT INTO cat_work_sites VALUES (91, 13)")
            conn.commit()
            conn.close()
            self.assertEqual(
                self._shown_posts(path, redact.adult_post_clause("p")),
                [14, 16])
        finally:
            os.unlink(path)

    def test_post_visibility_falls_back_when_no_projection(self):
        # A bare ledger database (no cat_works / cat_work_sites /
        # adult_denylist) still serves on the post's own flag — the fold
        # leg is skipped, never an error, and the predicate is exactly
        # the flag-only clause.
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE posts (id INTEGER PRIMARY KEY, "
                         "title TEXT, is_18_plus INTEGER DEFAULT 0)")
            conn.execute("INSERT INTO posts VALUES (1, 'Clean', 0)")
            conn.execute("INSERT INTO posts VALUES (2, 'Flagged', 1)")
            conn.commit()
            self.assertEqual(redact.post_visibility_clause(conn, "p"),
                             redact.adult_clause("p"))
            shown = [r[0] for r in conn.execute(
                f"SELECT id FROM posts p WHERE "
                f"{redact.post_visibility_clause(conn, 'p')} ORDER BY id")]
            self.assertEqual(shown, [1])
            conn.close()
        finally:
            os.unlink(path)


class G12ViewerResidualTests(FixtureMixin):
    """G1.2 on the two v1 serving paths: the list and the detail-by-id.

    The fixture ledger has three posts (two clean, one flagged). The
    second clean post is folded into a flagged work — the residual —
    and a fourth clean post is folded into a denylisted work. Both must
    be invisible on `/api/v1/posts` and on `/api/v1/posts/<id>`, while
    the first clean post keeps serving.
    """

    def setUp(self):
        self.make_ledger()
        # NOTE: the fixture's second post is the SAME row as the first
        # (same clean title + year dedupes to one post id), so the
        # residual posts are two fresh distinct titles, not second_id.
        self.residual_flagged_id = fast_fetch.save_scraped_data(
            media("9xmovies", "https://9xmovies.example/residual-film/",
                  clean_title="Residual Flagged Film",
                  final_url="https://pixeldrain.com/u/ReSiDuAl01"))
        self.fourth_id = fast_fetch.save_scraped_data(
            media("bolly4u", "https://bolly4u.example/fourth-film/",
                  clean_title="Fourth Film",
                  final_url="https://pixeldrain.com/u/FoUrTh12"))
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS cat_works "
                         "(id INTEGER PRIMARY KEY, title TEXT, "
                         "is_18_plus INTEGER DEFAULT 0)")
            conn.execute("CREATE TABLE IF NOT EXISTS cat_work_sites "
                         "(work_id INTEGER, post_id INTEGER, "
                         "PRIMARY KEY (work_id, post_id))")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_cat_work_sites_post "
                         "ON cat_work_sites(post_id)")
            conn.execute("CREATE TABLE IF NOT EXISTS adult_denylist "
                         "(work_id INTEGER PRIMARY KEY, source TEXT, "
                         "decided_at TEXT)")
            conn.execute("INSERT INTO cat_works VALUES (91, 'Flagged Work', 1)")
            conn.execute("INSERT INTO cat_works VALUES (12, 'Denylisted Work', 0)")
            conn.execute("INSERT INTO cat_works VALUES (93, 'Clean Work', 0)")
            conn.execute("INSERT INTO adult_denylist VALUES "
                         "(12, 'g11-derivation-20261205', "
                         "'2026-12-05T23:30:00+05:00')")
            conn.execute("INSERT INTO cat_work_sites VALUES (91, ?)",
                         (self.residual_flagged_id,))
            conn.execute("INSERT INTO cat_work_sites VALUES (12, ?)",
                         (self.fourth_id,))
            conn.execute("INSERT INTO cat_work_sites VALUES (93, ?)",
                         (self.post_id,))
            conn.commit()

    def _list_ids(self):
        answer = viewer.api_v1_get_posts(limit=100)
        return [int(r["id"]) for r in answer["results"]], answer["total"]

    def test_v1_list_hides_the_residual_posts(self):
        ids, total = self._list_ids()
        self.assertNotIn(self.residual_flagged_id, ids)
        self.assertNotIn(self.fourth_id, ids)
        self.assertIn(self.post_id, ids)
        self.assertNotIn(self.adult_id, ids)

    def test_v1_list_total_excludes_the_residual_posts(self):
        _, total = self._list_ids()
        # Only the one clean post is public on this fixture: the flagged
        # post, the flagged-work residual and the denylisted-work residual
        # are all out of the count, so the total can never advertise them.
        self.assertEqual(total, 1)

    def test_v1_detail_hides_the_residual_posts(self):
        self.assertIsNone(
            viewer.api_v1_get_post_detail(self.residual_flagged_id))
        self.assertIsNone(viewer.api_v1_get_post_detail(self.fourth_id))
        self.assertIsNone(viewer.api_v1_get_post_detail(self.adult_id))
        detail = viewer.api_v1_get_post_detail(self.post_id)
        self.assertIsNotNone(detail)
        self.assertEqual(int(detail["id"]), int(self.post_id))


class DisplayTextTests(unittest.TestCase):
    """The rules that clean a *sentence*, not a word.

    A brand we do not know is the hard case: the vocabulary cannot name it, and
    guessing from word shape would eat the catalog. What saves us is that our
    scrapers announce a server with a marker word — so the sentence goes, not the
    language. These are the shapes found in the real 109k ledger.
    """

    def setUp(self):
        redact.set_needles(redact.site_needles(), redact.site_text_needles())
        self.addCleanup(redact.set_needles, redact.BASE_NEEDLES, redact.BASE_NEEDLES)

    def test_a_server_introduction_is_cut_whole(self):
        # "IQSmart"/"VidZee"/"Peachify" are not in any vocabulary — plain-shaped
        # words we have never heard. The marker is enough.
        for text, want in (
                ("Dune Stream Server IQSmart", "Dune"),
                ("Dune Stream Server VidZee - Recommended", "Dune"),
                ("Dune (2024) S01E02 Server 03", "Dune (2024) S01E02"),
                ("Dune (2024) S01E02 Server", "Dune (2024) S01E02"),
                ("Dune (2024) Stream Movie HQ", "Dune (2024)")):
            self.assertEqual(redact.scrub_text(text), want, text)

    def test_a_label_that_is_only_a_server_introduction_says_nothing(self):
        # Empty beats vague: the caller falls back to our own `clean_title`.
        for text in ("Direct Link", "Watch Online", "Google Drive Direct Link",
                     "Online Stream", "Server 2", "All Direct Links"):
            self.assertEqual(redact.scrub_text(text), "", text)

    def test_the_marker_word_alone_is_not_a_server(self):
        # The cut is anchored to a marker *phrase*, or to a marker at the end of
        # the string, precisely so that a real title keeps its own words.
        for text in ("The Server Room (2019)", "Server (2022) Full Movie",
                     "The Links (1979)"):
            self.assertEqual(redact.scrub_text(text), text)

    def test_a_digit_leading_brand_is_a_brand_not_a_size(self):
        # 1XPlayer / 7starhd / 9xmovies all open with a digit; 1080p / 650MB /
        # 1920x1080 genuinely are sizes and must survive the cleaner.
        for brand in ("1XPlayer", "7starhd", "9xmovies", "g-direct", "v-cloud"):
            self.assertTrue(redact.brand_shaped(brand.lower()), brand)
        for size in ("1080p", "2160p", "650MB", "1920x1080", "4K", "10-bit"):
            self.assertFalse(redact.brand_shaped(size.lower()), size)
        redact.set_needles({"1xplayer", "vegamovies"})
        out = redact.scrub_text("Dune (2024) Online Stream (1XPlayer) HD")
        self.assertNotIn("1xplayer", out.lower())
        self.assertTrue(out.startswith("Dune (2024)"), out)

    def test_a_deleted_domain_leaves_no_orphan_tld(self):
        out = redact.scrub_text("The Terminal List (2026) 1080p WEB-DL x264 "
                                "| Vegamovies.is")
        self.assertNotIn(".is", out)
        self.assertTrue(out.endswith("x264"), out)

    def test_a_category_list_never_carries_a_domain_or_markup(self):
        scraped = json.dumps(["drama", "rogmovies.one", '{"@type":"ListItem"',
                              '"name":"Drama"}}', "secure.gravatar.com",
                              "download-dune-2024", "Action & Adventure"])
        self.assertEqual(json.loads(redact.public_list(scraped)),
                         ["drama", "Action & Adventure"])

    def test_a_cleaning_pass_that_empties_the_text_does_not_restore_it(self):
        # An older fallback returned the original when cleaning left nothing,
        # which put back the exact brand that had just been deleted.
        redact.set_needles({"rogmovies", "officialrogmovies"})
        self.assertEqual(redact.scrub_text("Rogmovies OfficialRogmovies"), "")

    def test_character_references_are_resolved_before_anything_is_matched(self):
        # A page says an apostrophe as `&#8217;` and a dash as `&#8211;`. Passing
        # that through is how the app came to display `JoJo&#8217;s`; decoding is
        # also what lets the brand rules see `Vegamovies` inside `Vega&sh;movies`
        # shaped text, so it happens first, not last.
        for text, want in (
                ("JoJo&#8217;s Bizarre Adventure", "JoJo’s Bizarre Adventure"),
                ("Chapter III &#8211; The Curse", "Chapter III – The Curse"),
                ("Tom &amp; Jerry Kids Show", "Tom & Jerry Kids Show"),
                ("Klaus&nbsp;Production", "Klaus Production"),
                ("&#039;71", "'71")):
            self.assertEqual(redact.scrub_text(text), want, text)

    def test_a_double_escape_is_resolved_once_more_and_no_further(self):
        # A CMS that escaped its own escapes needs the second pass; the bound is
        # the point — a long `&amp;amp;…` chain must not make this spin forever.
        self.assertEqual(redact.scrub_text("Tom &amp;amp; Jerry"), "Tom & Jerry")
        deep = "Tom " + "&amp;" * 40 + " Jerry"
        self.assertTrue(redact.scrub_text(deep).startswith("Tom &"), deep[:60])


class ServeTimeCleanupTests(unittest.TestCase):
    """Dev-cleanup S2/S3 (2026-11-20): the v1 projection applies the same
    placeholder + genre rules as the v2 read model — one rule, every path.
    The stored rows keep the merge's literals (Zero Data Loss); the wire
    never carries them."""

    def _row(self, **overrides):
        row = {
            "id": 1, "title": "Blue Box", "clean_title": "Blue Box",
            "year": 2024, "content_type": "series", "seasons": 1,
            "imdb_rating": "8.6", "imdb_id": None, "tmdb_id": None,
            "genres": '["Animes", "COMPLETED", "Hindi Dub", "NETFLIX", "Action"]',
            "synopsis": "A boy plays badminton.", "is_animated": 1,
            "industry": "Unknown", "country": "Unknown",
            "language": "Unknown", "release_count": 3, "source_count": 5,
        }
        row.update(overrides)
        return row

    def test_v1_post_brief_curates_genres_like_v2(self):
        out = redact.project(self._row(), "post_brief")
        self.assertEqual(json.loads(out["genres"]), ["Anime", "Action"])
        self.assertEqual(out["genres"],
                         json.dumps(["Anime", "Action"], ensure_ascii=False))

    def test_v1_post_brief_nulls_unknown_language_in_every_shape(self):
        for stored in ("Unknown", '["Unknown"]', "  N/A  "):
            out = redact.project(self._row(language=stored), "post_brief")
            self.assertIsNone(out["language"], stored)
        # A mixed list keeps its real languages and drops the placeholder.
        out = redact.project(self._row(language="Hindi, Unknown"), "post_brief")
        self.assertEqual(out["language"], "Hindi")
        out = redact.project(self._row(language="Hindi, English"), "post_brief")
        self.assertEqual(out["language"], "Hindi, English")

    def test_v1_post_brief_keeps_real_values_and_diacritics(self):
        out = redact.project(
            self._row(language="Hindi", industry="Bollywood",
                      country="Côte d'Ivoire"), "post_brief")
        self.assertEqual(out["language"], "Hindi")
        self.assertEqual(out["industry"], "Bollywood")
        self.assertEqual(out["country"], "Côte d'Ivoire")

    def test_public_list_cleans_comma_values_and_keeps_shape(self):
        self.assertEqual(redact.public_list("Action, NETFLIX"), "Action")
        self.assertEqual(redact.public_list("Hindi, Unknown"), "Hindi")
        self.assertEqual(redact.public_list("Unknown"), "")
        self.assertEqual(
            json.loads(redact.public_list('["Action", "NETFLIX"]')),
            ["Action"])

    def test_null_placeholders_is_shape_preserving(self):
        self.assertIsNone(redact.null_placeholders("Unknown"))
        self.assertIsNone(redact.null_placeholders("  N/A  "))
        self.assertIsNone(redact.null_placeholders(None))
        self.assertIsNone(redact.null_placeholders('["Unknown"]'))
        self.assertEqual(redact.null_placeholders("Hindi, Unknown"), "Hindi")
        self.assertEqual(redact.null_placeholders('["Hindi", "Unknown"]'),
                         '["Hindi"]')
        self.assertEqual(redact.null_placeholders("Hindi"), "Hindi")
        # Junk genre tokens are serve-time curation, never a write-time
        # deletion: the ledger keeps them, the wire drops them.
        self.assertEqual(redact.null_placeholders('["NETFLIX", "Action"]'),
                         '["NETFLIX", "Action"]')
        self.assertEqual(redact.null_placeholders(["Hindi", "Unknown"]),
                         ["Hindi"])


class HandleTests(unittest.TestCase):
    SECRET = "unit-test-secret"

    def test_token_round_trip_and_tamper_rejection(self):
        # Session 107: the old assertion — "the decimal id never appears in
        # the base64url handle" — is false ~40% of the time by chance (a
        # random base64url string contains "1" more often than not), so the
        # test flaked. Opacity is a structural property, not a substring
        # one: the handle is 28 base64url chars, is not the bare id, is not
        # all digits (so it never parses as a plain row id), parses back to
        # the id — including under signed_only, which rejects the plain form
        # outright — and any tampering kills it.
        for number in (1, 7, 4096, 2 ** 31 - 1):
            token = redact.mint_token(number, self.SECRET)
            self.assertEqual(len(token), 28,
                             "a v2 handle is 21 bytes, base64url without padding")
            self.assertNotEqual(token, str(number),
                                "the handle must not be the id")
            self.assertFalse(token.isdigit(),
                             "the handle must not parse as a plain row id")
            self.assertEqual(redact.parse_token(token, self.SECRET), number)
            self.assertEqual(
                redact.parse_token(token, self.SECRET, signed_only=True),
                number,
                "the minted handle must parse where a plain id may not")
        forged = redact.mint_token(42, self.SECRET)
        self.assertIsNone(redact.parse_token(_tamper_middle(forged), self.SECRET))
        self.assertIsNone(redact.parse_token(forged, "another-secret"))
        self.assertIsNone(redact.parse_token("not-a-token", self.SECRET))
        self.assertIsNone(redact.parse_token("", self.SECRET))

    def test_plain_digits_parse_only_where_we_allow_enumeration(self):
        """Row ids are enumerable, so the plain form survives on loopback for the
        operator's curl and dies on the public port, where only a handle we minted
        resolves."""
        self.assertEqual(redact.parse_token("123", self.SECRET), 123)
        self.assertIsNone(redact.parse_token("123", self.SECRET, signed_only=True))
        self.assertIsNone(redact.parse_token(123, self.SECRET, signed_only=True))
        token = redact.mint_token(123, self.SECRET)
        self.assertEqual(redact.parse_token(token, self.SECRET, signed_only=True), 123)

    def test_text_handles_round_trip(self):
        value = "https://img.hdhub4u.example/poster.jpg"
        token = redact.mint_text(value, self.SECRET)
        self.assertNotIn("hdhub4u", token)
        self.assertEqual(redact.parse_text(token, self.SECRET), value)
        self.assertIsNone(redact.parse_text(_tamper_middle(token), self.SECRET))

    def test_download_credit_token_round_trip_and_no_pass_confusion(self):
        """A credit token is a different capability from a VIP pass: it signs a
        row id, not an expiry, under its own version and tag domain — so a pass
        must never parse as a credit and a credit must never parse as a pass,
        even though both are signed the same way."""
        token = redact.mint_download_credit(42, self.SECRET)
        self.assertEqual(redact.parse_download_credit(token, self.SECRET), 42)
        self.assertIsNone(redact.parse_download_credit(_tamper_middle(token), self.SECRET))
        self.assertIsNone(redact.parse_download_credit(token, "another-secret"))
        self.assertIsNone(redact.parse_download_credit("not-a-token", self.SECRET))
        self.assertIsNone(redact.parse_download_credit("", self.SECRET))
        vip = redact.mint_vip_pass(time.time() + 300, self.SECRET)
        self.assertIsNone(redact.parse_download_credit(vip, self.SECRET))
        self.assertIsNone(redact.parse_vip_pass(token, self.SECRET))

    def test_live_tv_handle_round_trip_and_no_other_handle_confusion(self):
        """A TV handle is a different capability from a movie handle, a
        credit and a VIP pass: it signs a registry channel id plus an
        expiry under its own version and tag domain — so no other handle
        kind must ever parse as a TV handle, and a TV handle must never
        parse as any of them."""
        token = redact.mint_live_tv_handle(7, self.SECRET, now=1_700_000_000.0)
        self.assertEqual(len(token), 34,
                         "a v5 TV handle is 25 bytes, base64url without padding")
        self.assertFalse(token.isdigit(),
                         "the handle must not parse as a plain row id")
        self.assertEqual(redact.parse_live_tv_handle(
            token, self.SECRET, now=1_700_000_100.0), 7)
        self.assertIsNone(redact.parse_live_tv_handle(
            _tamper_middle(token), self.SECRET, now=1_700_000_100.0))
        self.assertIsNone(redact.parse_live_tv_handle(
            token, "another-secret", now=1_700_000_100.0))
        self.assertIsNone(redact.parse_live_tv_handle(
            "not-a-token", self.SECRET))
        self.assertIsNone(redact.parse_live_tv_handle("", self.SECRET))
        # Expired: a harvested handle dies on its own after its TTL.
        self.assertIsNone(redact.parse_live_tv_handle(
            token, self.SECRET, now=1_700_000_000.0 + 86400 + 1))
        # No other handle kind parses as a TV handle, and a TV handle
        # parses as none of them.
        movie = redact.mint_token(7, self.SECRET)
        self.assertIsNone(redact.parse_live_tv_handle(movie, self.SECRET))
        self.assertIsNone(redact.parse_token(token, self.SECRET))
        credit = redact.mint_download_credit(7, self.SECRET)
        self.assertIsNone(redact.parse_live_tv_handle(credit, self.SECRET))
        self.assertIsNone(redact.parse_download_credit(token, self.SECRET))
        vip = redact.mint_vip_pass(time.time() + 300, self.SECRET)
        self.assertIsNone(redact.parse_live_tv_handle(vip, self.SECRET))
        self.assertIsNone(redact.parse_vip_pass(token, self.SECRET))

    def test_token_expires_after_its_ttl(self):
        """A minted handle dies on its own: the expiry is inside the token,
        so a harvested handle is a day's window, not a forever one."""
        moment = 1_700_000_000.0
        token = redact.mint_token(123, self.SECRET, ttl_seconds=3600, now=moment)
        self.assertEqual(redact.parse_token(token, self.SECRET, now=moment), 123)
        self.assertEqual(
            redact.parse_token(token, self.SECRET, now=moment + 3599), 123)
        self.assertIsNone(
            redact.parse_token(token, self.SECRET, now=moment + 3600))
        self.assertIsNone(
            redact.parse_token(token, self.SECRET, now=moment + 99999))

    def test_version_one_handles_still_parse(self):
        """Handles minted before the expiry change (version 1, no expiry)
        keep working through the deploy transition; nothing mints them any
        more, and the tamper rule is unchanged."""
        import hashlib
        import hmac as hmac_mod
        import struct
        raw = struct.pack(">q", 77)
        body = bytes(a ^ b for a, b in zip(
            raw, redact._keystream(self.SECRET, len(raw), "id")))
        tag = hmac_mod.new(self.SECRET.encode("utf-8"), body,
                           hashlib.sha256).digest()[:4]
        token = redact._b64(bytes([redact._TOKEN_VERSION]) + body + tag)
        self.assertEqual(redact.parse_token(token, self.SECRET), 77)
        self.assertIsNone(redact.parse_token(_tamper_middle(token), self.SECRET))

    def test_stream_secret_is_stable_and_persisted_outside_the_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.db"
            sqlite3.connect(path).execute("CREATE TABLE posts (id INTEGER PRIMARY KEY)")
            sqlite3.connect(path).commit()
            os.environ.pop("RADD_STREAM_SECRET", None)
            first = redact.stream_secret(path)
            self.assertEqual(redact.stream_secret(path), first)
            # The secret lives in a 0600 file beside the catalog — never in
            # the catalog database itself, so a catalog backup cannot forge
            # every handle it holds.
            secret_file = Path(tmp) / "stream_secret.key"
            self.assertTrue(secret_file.exists())
            self.assertEqual(oct(secret_file.stat().st_mode & 0o777), "0o600")
            self.assertEqual(secret_file.read_text().strip(), first)
            rows = sqlite3.connect(path).execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name='server_state'").fetchall()
            self.assertEqual(rows, [])

    def test_stream_secret_migrates_a_legacy_database_secret_to_the_file(self):
        """An install that already persisted its secret in the catalog's
        ``server_state`` keeps the SAME secret (outstanding passes and
        credits stay valid) but moves it to the file on first read."""
        import base64
        legacy = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.db"
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE server_state "
                         "(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO server_state(key, value) VALUES(?, ?)",
                         ("stream_secret", legacy))
            conn.commit()
            conn.close()
            os.environ.pop("RADD_STREAM_SECRET", None)
            self.assertEqual(redact.stream_secret(path), legacy)
            secret_file = Path(tmp) / "stream_secret.key"
            self.assertEqual(secret_file.read_text().strip(), legacy)
            self.assertEqual(redact.stream_secret(path), legacy)

    def test_stream_secret_fails_closed_when_no_secret_can_be_persisted(self):
        """Audit critical 4: no constant fallback may ever sign a handle.

        With no environment secret and no usable catalog path the function must
        raise — refusing to mint — and the retired constant must appear nowhere,
        including in the error text."""
        prev = os.environ.pop("RADD_STREAM_SECRET", None)
        try:
            with self.assertRaises(RuntimeError) as raised:
                redact.stream_secret(None)
            self.assertNotIn("radd-stream-dev-secret-unconfigured",
                             str(raised.exception))
            with self.assertRaises(RuntimeError):
                redact.stream_secret("/proc/definitely-not-a-writable-db/catalog.db")
            if prev is not None:
                os.environ["RADD_STREAM_SECRET"] = prev
                self.assertEqual(redact.stream_secret(None), prev)
        finally:
            os.environ.pop("RADD_STREAM_SECRET", None)
            if prev is not None:
                os.environ["RADD_STREAM_SECRET"] = prev

    def test_stream_secret_generates_and_persists_a_random_key_at_first_install(self):
        """A brand-new install (no db file, no parent directory) gets its own
        random persisted key, never a shared or repeated one. The key is
        persisted in the 0600 secret file beside the catalog — the catalog
        database itself is never created just to hold it."""
        prev = os.environ.pop("RADD_STREAM_SECRET", None)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "fresh" / "catalog.db"
                self.assertFalse(path.exists())
                secret = redact.stream_secret(path)
                secret_file = Path(tmp) / "fresh" / "stream_secret.key"
                self.assertTrue(secret_file.exists(),
                                "first install must persist the key")
                self.assertFalse(path.exists(),
                                 "the catalog must not be created to hold a key")
                self.assertNotEqual(secret, "radd-stream-dev-secret-unconfigured")
                self.assertGreaterEqual(len(secret), 32)
                other = redact.stream_secret(Path(tmp) / "other" / "catalog.db")
                self.assertNotEqual(secret, other,
                                    "per-install keys must not collide")
                self.assertEqual(redact.stream_secret(path), secret)
        finally:
            if prev is not None:
                os.environ["RADD_STREAM_SECRET"] = prev

    def test_viewer_signing_secret_never_caches_a_failure_or_a_constant(self):
        prev_global = viewer._SIGNING_SECRET
        viewer._SIGNING_SECRET = None
        try:
            def boom(_db_path=None):
                raise RuntimeError("storage unavailable")
            with patch.object(redact, "stream_secret", boom):
                with self.assertRaises(RuntimeError):
                    viewer.signing_secret()
            self.assertIsNone(viewer._SIGNING_SECRET,
                              "a failed lookup must not be cached")
            with patch.object(redact, "stream_secret",
                              lambda _db_path=None: "recovered-secret"):
                self.assertEqual(viewer.signing_secret(), "recovered-secret")
            self.assertNotEqual(viewer.signing_secret(),
                                "radd-stream-dev-secret-unconfigured")
        finally:
            viewer._SIGNING_SECRET = prev_global

    def test_art_value_passes_public_cdn_and_wraps_everything_else(self):
        url = redact.public_art_value("https://image.tmdb.org/t/p/w500/a.jpg", 5,
                                      self.SECRET, "http://our.host", "poster", 0)
        self.assertEqual(url, "https://image.tmdb.org/t/p/w500/a.jpg")
        wrapped = redact.public_art_value("https://img.hdhub4u.example/a.jpg", 5,
                                          self.SECRET, "http://our.host", "poster", 0)
        self.assertTrue(wrapped.startswith("http://our.host/api/v1/art?id="), wrapped)
        self.assertNotIn("hdhub4u", wrapped)
        self.assertIn("t=works", redact.public_art_value(
            "https://img.hdhub4u.example/a.jpg", 5, self.SECRET, "http://our.host",
            "backdrop", 2, table="works"))
        self.assertTrue(redact.public_art_value(
            "https://img.hdhub4u.example/a.jpg", 5, self.SECRET, "", "poster", 0
        ).startswith("/api/v1/art?"))


class RateLimiterTests(unittest.TestCase):
    def test_bucket_consumes_resets_and_reports_the_ietf_triple(self):
        limiter = redact.RateLimiter(limits={"browse": (3, 60.0)})
        client = "10.0.0.1"
        for expected in (2, 1, 0):
            verdict = limiter.check("browse", client)
            self.assertTrue(verdict["allowed"])
            self.assertEqual(verdict["remaining"], expected)
            self.assertEqual(verdict["limit"], 3)
            self.assertGreaterEqual(verdict["reset"], 0)
        blocked = limiter.check("browse", client)
        self.assertFalse(blocked["allowed"])
        self.assertGreaterEqual(blocked["retry_after"], 1)
        names = [name for name, _ in limiter.headers(blocked)]
        self.assertEqual(names, ["RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset"])
        # A different client is a different bucket.
        self.assertTrue(limiter.check("browse", "10.0.0.2")["allowed"])
        # The window reopens.
        later = __import__("time").time() + 120
        self.assertTrue(limiter.check("browse", client, moment=later)["allowed"])

    def test_documented_budgets(self):
        self.assertEqual(redact.BUCKET_LIMITS["play"][0], 30)
        # Art left play for its own bucket (Robo 501 re-test, 2026-11-14):
        # a grid paints dozens of posters a minute, and sharing play's
        # 30/min 429'd the next real Play. 120/min, like warm.
        self.assertEqual(redact.BUCKET_LIMITS["art"][0], 120)
        self.assertEqual(redact.BUCKET_LIMITS["art"][1], 60.0)
        # Verified 2026-11-12 (baseline): browse is 60/min, NOT 10/min
        # — the 10 only ever applied to /stats. 60 stays; see the
        # BUCKET_LIMITS comment for the CGNAT reasoning.
        self.assertEqual(redact.BUCKET_LIMITS["browse"][0], 60)
        self.assertEqual(redact.BUCKET_LIMITS["reports"][0], 10)

    def test_the_bucket_key_is_the_address_the_edge_saw_not_the_one_claimed(self):
        # Measured live on the public edge before this existed: three requests
        # with three invented X-Forwarded-For values each got `Remaining: 59`,
        # because the limiter keyed on the caller's own string.
        class _Handler:
            def __init__(self, peer, **headers):
                self.client_address = (peer, 41234)
                self.headers = dict(headers)

        behind_proxy = "203.0.113.7"
        spoofed = _Handler("127.0.0.1",
                           **{"X-Real-IP": behind_proxy,
                              "X-Forwarded-For": "1.2.3.4, 9.9.9.9"})
        self.assertEqual(redact.client_ip(spoofed), behind_proxy,
                         "X-Real-IP is what nginx set from $remote_addr; the "
                         "first XFF entry is what the caller typed")
        # With no X-Real-IP (a proxy that only appends), the entry our edge
        # appended is the last one, not the first.
        appended = _Handler("127.0.0.1",
                            **{"X-Forwarded-For": "1.2.3.4, 9.9.9.9"})
        self.assertEqual(redact.client_ip(appended), "9.9.9.9")
        # A direct hit that did not come through nginx trusts no header at all.
        direct = _Handler("198.51.100.9",
                          **{"X-Forwarded-For": "1.2.3.4", "X-Real-IP": "1.2.3.4"})
        self.assertEqual(redact.client_ip(direct), "198.51.100.9")
        # And a caller cannot make two spoofed strings look like two strangers:
        # through our edge they arrive as one bucket, keyed on the real peer.
        limiter = redact.RateLimiter(limits={"browse": (2, 60.0)})
        for claim in ("1.2.3.4", "9.9.9.9", "192.0.2.66"):
            key = redact.client_ip(_Handler("127.0.0.1",
                                            **{"X-Real-IP": "203.0.113.7",
                                               "X-Forwarded-For": claim}))
            self.assertEqual(key, "203.0.113.7")
        for _ in range(2):
            self.assertTrue(limiter.check("browse", "203.0.113.7")["allowed"])
        self.assertFalse(limiter.check("browse", "203.0.113.7")["allowed"])

    def test_cf_connecting_ip_is_the_per_user_key_behind_cloudflare(self):
        # Scale bottleneck #1 (2026-11-20): nginx had no real_ip config, so
        # X-Real-IP was the Cloudflare edge IP and every user behind one edge
        # shared one bucket. The nginx `real_ip` patch has since landed (live
        # 2026-11-23: `real_ip_header CF-Connecting-IP` plus the full CF
        # ranges), so `$remote_addr` — and therefore `X-Real-IP` — is the
        # real user address on the Cloudflare path, and it is read FIRST.
        # `CF-Connecting-IP` is only the fallback for an edge that forwards
        # it without setting `X-Real-IP`, and a typed value must never
        # override the address nginx itself saw: on the direct-IP path a
        # client can send any `CF-Connecting-IP` and nginx passes it through
        # untouched, so reading it first minted fresh buckets at will.
        class _Handler:
            def __init__(self, peer, **headers):
                self.client_address = (peer, 41234)
                self.headers = dict(headers)

        edge = "172.68.174.168"
        user_a, user_b = "203.0.113.11", "203.0.113.22"
        # Two users behind one edge are two buckets, not one: nginx already
        # resolved each to their own address, so X-Real-IP names the user.
        for user in (user_a, user_b):
            self.assertEqual(
                redact.client_ip(_Handler(
                    "127.0.0.1",
                    **{"CF-Connecting-IP": user,
                       "X-Real-IP": user,
                       "X-Forwarded-For": f"{user}, {edge}"})), user)
        limiter = redact.RateLimiter(limits={"browse": (2, 60.0)})
        for _ in range(2):
            self.assertTrue(limiter.check("browse", user_a)["allowed"])
        self.assertFalse(limiter.check("browse", user_a)["allowed"])
        # The other user still has their own budget.
        self.assertTrue(limiter.check("browse", user_b)["allowed"])
        # A spoofed CF-Connecting-IP must not override X-Real-IP: the direct
        # path types any value, nginx passes it through, and only the address
        # nginx set from $remote_addr is the edge's own measurement.
        self.assertEqual(redact.client_ip(_Handler(
            "127.0.0.1",
            **{"CF-Connecting-IP": "198.51.100.99",
               "X-Real-IP": user_a})), user_a)
        # With no X-Real-IP (an edge that only forwards CF-Connecting-IP),
        # the header is still the per-user key.
        self.assertEqual(redact.client_ip(_Handler(
            "127.0.0.1",
            **{"CF-Connecting-IP": user_a,
               "X-Forwarded-For": f"{user_a}, {edge}"})), user_a)
        # From a non-loopback peer the header is ignored, like X-Real-IP.
        direct = _Handler("198.51.100.9",
                          **{"CF-Connecting-IP": user_a,
                             "X-Real-IP": user_a,
                             "X-Forwarded-For": user_a})
        self.assertEqual(redact.client_ip(direct), "198.51.100.9")
        # Absent header falls back to X-Real-IP exactly as before.
        self.assertEqual(redact.client_ip(_Handler(
            "127.0.0.1", **{"X-Real-IP": edge})), edge)


class WarmBucketTests(unittest.TestCase):
    """Warm presses (`redirect=0`) pay the warm bucket, never play.

    Robo 501 (2026-11-14): 132 stream presses in 5 min drained the 30/min
    play bucket before Play was tapped, so the player 429'd on a link that
    was alive. The split: a press that asks for metadata instead of the
    file pays `warm` (120/min); a real press still pays `play` (30/min).
    """

    def test_warm_is_declared_and_larger_than_play(self):
        self.assertIn("warm", redact.BUCKET_LIMITS)
        warm_limit, warm_window = redact.BUCKET_LIMITS["warm"]
        self.assertGreater(warm_limit, redact.BUCKET_LIMITS["play"][0])
        self.assertEqual(warm_window, 60.0)

    def test_redirect_zero_is_warm_on_every_redirector(self):
        for target in ("/api/v1/stream?id=x&redirect=0",
                       "/api/v1/download?id=x&redirect=0",
                       "/api/v2/resolve/x?redirect=0",
                       "/api/v1/stream?id=x&redirect=false",
                       "/api/v1/stream?id=x&redirect=no",
                       "/api/v2/resolve/x?redirect=false"):
            path = target.split("?")[0]
            self.assertTrue(viewer._warm_press(path, target), target)

    def test_a_real_press_is_never_warm(self):
        for target in ("/api/v1/stream?id=x&redirect=1",
                       "/api/v1/stream?id=x&redirect=true",
                       "/api/v1/stream?id=x&redirect=yes",
                       "/api/v1/stream?id=x",
                       "/api/v1/download?id=x&redirect=1",
                       "/api/v2/resolve/x?redirect=1",
                       "/api/v2/resolve/x",
                       "/api/v1/posts?redirect=0",
                       "/api/v1/art?id=x&redirect=0"):
            path = target.split("?")[0]
            self.assertFalse(viewer._warm_press(path, target), target)

    def test_bucket_for_routes_warm_presses_to_warm(self):
        bucket_for = viewer.DashboardHandler._bucket_for
        for path in ("/api/v1/stream", "/api/v1/download"):
            self.assertEqual(bucket_for(None, path, warm=True), "warm", path)
            self.assertEqual(bucket_for(None, path, warm=False), "play", path)
        # Art has no warm form, but it no longer pays play either: a grid
        # paints dozens of posters a minute, and sharing play's 30/min
        # 429'd the next real Play (Robo 501 re-test, 2026-11-14). m3u
        # still pays play.
        self.assertEqual(bucket_for(None, "/api/v1/art", warm=True), "art")
        self.assertEqual(bucket_for(None, "/api/v1/art", warm=False), "art")
        self.assertEqual(bucket_for(None, "/api/m3u", warm=True), "play")
        # The v2 resolve route warms through the same flag.
        self.assertEqual(bucket_for(None, "/api/v2/resolve/9", warm=True),
                         "warm")
        self.assertEqual(bucket_for(None, "/api/v2/resolve/9", warm=False),
                         "play")
        # Everything else is untouched by the flag.
        self.assertEqual(bucket_for(None, "/api/v1/posts", warm=True), "browse")
        self.assertEqual(bucket_for(None, "/api/v2/works/1", warm=True),
                         "browse")


class ArtBucketTests(unittest.TestCase):
    """`/api/v1/art` pays its own bucket, never play.

    Robo 501 re-test (2026-11-14): 4x 429 on art beside 9x 429 on stream
    in the same window — a grid painting dozens of posters shared play's
    30/min budget, so a poster burst 429'd the next real Play. Art has no
    warm form (there is no `redirect=0` descriptor for a poster), so it
    gets a bucket of its own: 120/min, the same headroom as warm.
    """

    def test_art_is_declared_and_larger_than_play(self):
        self.assertIn("art", redact.BUCKET_LIMITS)
        art_limit, art_window = redact.BUCKET_LIMITS["art"]
        self.assertGreater(art_limit, redact.BUCKET_LIMITS["play"][0])
        self.assertEqual(art_limit, 120)
        self.assertEqual(art_window, 60.0)

    def test_art_routes_to_art_whatever_the_warm_flag_says(self):
        bucket_for = viewer.DashboardHandler._bucket_for
        self.assertEqual(bucket_for(None, "/api/v1/art", warm=True), "art")
        self.assertEqual(bucket_for(None, "/api/v1/art", warm=False), "art")
        # The neighbours are untouched: a real press still pays play.
        self.assertEqual(bucket_for(None, "/api/v1/stream", warm=False),
                         "play")
        self.assertEqual(bucket_for(None, "/api/v1/download", warm=False),
                         "play")
        self.assertEqual(bucket_for(None, "/api/m3u", warm=False), "play")


class NeedleVocabularyTests(FixtureMixin):
    def setUp(self):
        self.make_ledger()

    def test_needles_grow_with_the_data_not_with_the_source(self):
        broad = redact.site_needles(self.db_path)
        self.assertIn("vegamovies", broad)          # curated baseline
        self.assertIn("gamerxyt", broad)            # whatever the ledger recorded
        self.assertIn("pixeldrain", broad)          # a hoster service column
        text = redact.site_text_needles(self.db_path)
        self.assertIn("vegamovies", text)
        self.assertNotIn("unknown", text)
        for token in redact.GENERIC_TOKENS:
            self.assertNotIn(token, broad, "an English word is not a needle")

    def test_source_name_prose_contributes_only_its_brand_word(self):
        broad = redact.site_needles(self.db_path)
        self.assertIn("hubcloud", broad)
        for whole in ("hubcloud link", "⚡ pixeldrain [direct cdn]"):
            self.assertNotIn(whole, broad)


class NeedleSnapshotTests(FixtureMixin):
    """The projected needle snapshot (Session 147): site_needles() at process
    start reads ~1,300 rows from `site_needle_values` instead of two DISTINCT
    scans over download_sources (~12.8s on the live catalog)."""

    def setUp(self):
        self.make_ledger()
        self._plant_distinctive_service()

    def _plant_distinctive_service(self):
        """Give one ledger row a service name that exists nowhere else — not
        in BASE_NEEDLES, not in the registry, not in posts — so the test can
        tell the snapshot apart from every other vocabulary source."""
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("SELECT id FROM download_sources LIMIT 1").fetchone()
            conn.execute(
                "UPDATE download_sources SET service = 'zzsnapshotprobe', "
                "source_name = 'Zzsnapshotprobe Mirror' WHERE id = ?",
                (row[0],))

    def _plant_distinctive_site(self):
        """Give one post a source_site that exists nowhere else — not in
        BASE_NEEDLES, not in the registry — so the test can tell the
        snapshot apart from every other vocabulary source."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE posts SET source_site = 'zzsnapshotsite'"
                " WHERE id = ?", (self.post_id,))
            conn.commit()

    def _build_snapshot(self, stamp="T1", projected="T1"):
        with sqlite3.connect(self.db_path) as conn:
            count = redact.rebuild_site_needle_snapshot(conn)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS cat_projection_meta "
                "(key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "INSERT OR REPLACE INTO cat_projection_meta VALUES "
                "('needle_snapshot_at', ?)", (stamp,))
            conn.execute(
                "INSERT OR REPLACE INTO cat_projection_meta VALUES "
                "('projected_at', ?)", (projected,))
            conn.commit()
        return count

    def test_snapshot_matches_the_live_scan(self):
        before = redact.site_needles(self.db_path)
        self.assertIn("zzsnapshotprobe", before)
        count = self._build_snapshot()
        self.assertGreater(count, 0)
        after = redact.site_needles(self.db_path)
        self.assertEqual(before, after)
        with sqlite3.connect(self.db_path) as conn:
            stored = {r[0] for r in
                      conn.execute("SELECT value FROM site_needle_values")}
        self.assertIn("zzsnapshotprobe", stored)

    def test_snapshot_serves_after_the_rows_are_gone(self):
        self._build_snapshot()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM download_sources")
            conn.commit()
        # The live scan now finds nothing, but the snapshot still serves it.
        self.assertIn("zzsnapshotprobe", redact.site_needles(self.db_path))

    def test_stale_snapshot_falls_back_to_the_live_scan(self):
        self._build_snapshot(stamp="T1", projected="T2")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM download_sources")
            conn.commit()
        # Stamps disagree, so the snapshot is ignored and the live scan —
        # which now finds nothing — is the honest answer.
        self.assertNotIn("zzsnapshotprobe", redact.site_needles(self.db_path))

    def test_text_snapshot_serves_source_site_after_posts_gone(self):
        # Search-speed (2026-11-17): site_needles() reads the source_site
        # vocabulary from the projected text snapshot, not from a live
        # DISTINCT over cat_work_sites — so it must keep serving after the
        # source rows are gone, exactly like the service snapshot.
        self._plant_distinctive_site()
        self._build_snapshot()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM posts")
            conn.commit()
        self.assertIn("zzsnapshotsite", redact.site_needles(self.db_path))

    def test_stale_text_snapshot_falls_back_to_the_live_scan(self):
        self._plant_distinctive_site()
        self._build_snapshot(stamp="T1", projected="T2")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM posts")
            conn.commit()
        # Stamps disagree, so the text snapshot is ignored and the live
        # scan — which now finds nothing — is the honest answer.
        self.assertNotIn("zzsnapshotsite", redact.site_needles(self.db_path))

    def test_rebuild_on_a_db_without_download_sources_returns_zero(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "empty.db")
            with sqlite3.connect(path) as conn:
                self.assertEqual(redact.rebuild_site_needle_snapshot(conn), 0)
                self.assertIsNone(redact._snapshot_needle_values(conn))
                self.assertIsNone(redact._snapshot_text_needle_values(conn))


class NeedleLargeDbTests(unittest.TestCase):
    """SEC-02 (2026-11-24): the needle guard skipped the download_sources
    scan on any DB with >= 100,000 rows unless an index literally named
    `idx_sources_service` existed — and no schema ever created one — so
    ~714 of 718 services never reached the needle set on the live
    catalog. These tests pin the production-size path: with a service
    index (under any name) the scan runs and the services land.
    """

    #: One row over the guard's 100,000-row threshold, so these tests
    #: exercise the >= 100k path and not the small-DB path.
    ROWS = 100_001
    #: A service name that exists nowhere else — not in BASE_NEEDLES, not
    #: in the registry, not in posts — so only the live scan can find it.
    PROBE = "zzbigdbprobe"

    def _make_big_ledger(self):
        """A temp DB with ROWS download_sources rows across 718 distinct
        services (the live catalog's count), built by init_db() so it
        carries the schema's own indexes."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "big.db"
        with patch.object(fast_fetch, "DB_PATH", self.db_path):
            fast_fetch.init_db()
        with sqlite3.connect(self.db_path) as conn:
            rows = [(1, "svc%03d" % (i % 718), "Mirror %d" % i)
                    for i in range(self.ROWS - 1)]
            rows.append((1, self.PROBE, "Zzbigdbprobe Mirror"))
            conn.executemany(
                "INSERT INTO download_sources (release_id, service, source_name)"
                " VALUES (?, ?, ?)",
                rows,
            )
            conn.commit()
        return self.db_path

    def test_production_size_db_with_schema_index_scans_services(self):
        self._make_big_ledger()
        needles = redact.site_needles(self.db_path)
        self.assertIn(self.PROBE, needles)
        self.assertIn("svc042", needles)

    def test_production_size_db_with_renamed_index_scans_services(self):
        # The guard matches on index coverage, not on the index name: an
        # index on service under any other name must also unlock the scan.
        self._make_big_ledger()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DROP INDEX IF EXISTS idx_sources_service")
            conn.execute(
                "CREATE INDEX idx_renamed_service_cover"
                " ON download_sources(service)")
            conn.commit()
        needles = redact.site_needles(self.db_path)
        self.assertIn(self.PROBE, needles)
        self.assertIn("svc042", needles)

    def test_production_size_db_without_any_service_index_still_skips(self):
        # The performance guard itself is unchanged: with no index covering
        # service on a >= 100k-row DB, the scan is still skipped — the
        # index is what closes the gap, not an unconditional full scan.
        self._make_big_ledger()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DROP INDEX IF EXISTS idx_sources_service")
            conn.commit()
        needles = redact.site_needles(self.db_path)
        self.assertNotIn(self.PROBE, needles)


class TextNeedleSnapshotTests(FixtureMixin):
    """The text-vocabulary snapshot (self-check 2026-11-16): site_text_needles()
    at process start reads ~30 rows from `site_text_needle_values` instead of
    a DISTINCT scan over posts — the other half of _ensure_schema's ~14s
    fresh-process cost. Same stamp, same fallback rules as the service snapshot."""

    def setUp(self):
        self.make_ledger()
        self._plant_distinctive_site()

    def _plant_distinctive_site(self):
        """Give one ledger row a source_site that exists nowhere else — not
        in BASE_NEEDLES, not in the registry — so the test can tell the
        snapshot apart from every other vocabulary source."""
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("SELECT id FROM posts LIMIT 1").fetchone()
            conn.execute(
                "UPDATE posts SET source_site = 'zztextprobe' WHERE id = ?",
                (row[0],))

    def _build_snapshot(self, stamp="T1", projected="T1"):
        with sqlite3.connect(self.db_path) as conn:
            count = redact.rebuild_site_needle_snapshot(conn)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS cat_projection_meta "
                "(key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "INSERT OR REPLACE INTO cat_projection_meta VALUES "
                "('needle_snapshot_at', ?)", (stamp,))
            conn.execute(
                "INSERT OR REPLACE INTO cat_projection_meta VALUES "
                "('projected_at', ?)", (projected,))
            conn.commit()
        return count

    def test_text_snapshot_matches_the_live_scan(self):
        before = redact.site_text_needles(self.db_path)
        self.assertIn("zztextprobe", before)
        count = self._build_snapshot()
        self.assertGreater(count, 0)
        after = redact.site_text_needles(self.db_path)
        self.assertEqual(before, after)
        with sqlite3.connect(self.db_path) as conn:
            stored = {r[0] for r in
                      conn.execute("SELECT value FROM site_text_needle_values")}
        self.assertIn("zztextprobe", stored)

    def test_text_snapshot_serves_after_the_rows_are_gone(self):
        self._build_snapshot()
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM posts")
            conn.commit()
        # The live scan now finds nothing, but the snapshot still serves it.
        self.assertIn("zztextprobe", redact.site_text_needles(self.db_path))

    def test_stale_text_snapshot_falls_back_to_the_live_scan(self):
        self._build_snapshot(stamp="T1", projected="T2")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM posts")
            conn.commit()
        # Stamps disagree, so the snapshot is ignored and the live scan —
        # which now finds nothing — is the honest answer.
        self.assertNotIn("zztextprobe", redact.site_text_needles(self.db_path))

    def test_text_needles_prefers_cat_work_sites_over_posts(self):
        # A site recorded only in cat_work_sites is found; a site recorded
        # only in posts is not — the posts scan is skipped when the work
        # table exists, the same preference site_needles() already makes.
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS cat_work_sites "
                "(work_id INTEGER, source_site TEXT)")
            conn.execute(
                "INSERT INTO cat_work_sites VALUES (1, 'zzworksite')")
            conn.commit()
        text = redact.site_text_needles(self.db_path)
        self.assertIn("zzworksite", text)
        self.assertNotIn("zztextprobe", text)
        broad = redact.site_needles(self.db_path)
        self.assertIn("zzworksite", broad)
        self.assertNotIn("zztextprobe", broad)

    def test_text_snapshot_built_from_cat_work_sites(self):
        # The rebuild takes the site vocabulary from cat_work_sites when
        # that table exists, so the snapshot and the serve path agree.
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS cat_work_sites "
                "(work_id INTEGER, source_site TEXT)")
            conn.execute(
                "INSERT INTO cat_work_sites VALUES (1, 'zzworksite')")
            conn.execute("DELETE FROM posts")
            conn.commit()
        self._build_snapshot()
        text = redact.site_text_needles(self.db_path)
        self.assertIn("zzworksite", text)
        self.assertNotIn("zztextprobe", text)


# ── 2. the live HTTP edge ────────────────────────────────────────────────────

class UnknownBrandAndDanglingWordTests(unittest.TestCase):
    """The two generic rules, measured against the whole 96k catalog.

    A curated needle list only knows the brands it has already met, and a
    deletion always leaves a hole behind. Both are closed by shape, and shape is
    the dangerous part: these tests are the honest text that the shape must not
    touch, taken from titles that really are in the catalog.
    """

    def setUp(self):
        redact.set_needles(redact.BASE_NEEDLES, redact.BASE_NEEDLES)
        self.addCleanup(redact.set_needles, redact.BASE_NEEDLES, redact.BASE_NEEDLES)

    def test_an_unheard_of_domain_goes_without_the_vocabulary_knowing_it(self):
        # None of these is a needle: the registry has never seen the mirror.
        for text, want in (
                ("Dune (2024) 1080p KatDrama.com", "Dune (2024) 1080p"),
                ("MovieHeist.net Presents", "Presents"),
                ("Watch on Moviesbaba.in Today", "Watch on Today"),
                ("Attack on Titan in PikaHD.com", "Attack on Titan in"),
                ("Dune – Some.Site", "Dune"),
                ("i.ytimg.com art", "art")):
            self.assertEqual(redact.scrub_text(text), want, text)

    def test_a_dotted_title_is_not_a_domain(self):
        # The catalog's own honest titles. Every one has a final segment that no
        # registrar sells, or a label too short to be a hostname.
        for text in ("Ra.One", "B.Tech Girly Gang", "C.I.Ape (2021) Dual Audio",
                     "A.I.SHA My Virtual Girlfriend", "Tenali Ramakrishna BA.BL",
                     "Unbending Mr.Fang", "U.S.A. Today", "Train.Dreams",
                     "Wedding.con", "The.Shadow.Effect.2017..XviD.AC3 EVO",
                     "Dune (2024) 5.1 DOLBY 10.12 GB 1.5GB x264",
                     "A film about e.g. money, i.e. value", "Mr. Jones",
                     "Kidnapping Inc.", "C.I.D."):
            self.assertTrue(redact.scrub_text(text), f"{text} was emptied")
        for text in ("Ra.One (2011)", "Train.Dreams", "Kidnapping Inc.",
                     "C.I.D.", "U.S.A. Today"):
            self.assertEqual(redact.scrub_text(text), text)

    def test_a_deletion_does_not_leave_a_dangling_connective(self):
        for text, want in (
                ("Dune (2024) Watch Free on KatDrama.com", "Dune (2024) Watch Free"),
                ("Movie (2024) Download Links of Vegamovies.is",
                 "Movie (2024) Download Links"),
                ("Dune and VegaMovies", "Dune"),
                ("Kong King of the Apes In All Vegamovies.com .",
                 "Kong King of the Apes In All")):
            out = redact.scrub_text(text)
            self.assertEqual(out, want, text)
            self.assertFalse(out.endswith((" on", " of", " and", " for", " .")), out)

    def test_a_hindi_blurb_loses_its_dangling_postposition(self):
        text = ("The Tinder Swindler 2022 डाउनलोड के लिए उपलब्ध सिर्फ़ "
                "KatMoviehd.pm पर | Dual Audio")
        out = redact.scrub_text(text)
        self.assertNotIn("पर", out)
        self.assertTrue(out.endswith("उपलब्ध | Dual Audio"), out)

    def test_a_one_word_title_is_never_peeled(self):
        # "From" and "Is" are real catalog titles, not leftovers.
        for text in ("From", "IS", "FROM", "Is", "The", "A"):
            self.assertEqual(redact.scrub_text(text), text)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _stage2_stale_fixture_probe(url, referer, kind_hint):
    """Stage-2 gate probe for the stale/demoted fixtures: only the
    fixture's own media.example.test address passes. Every sibling
    fixture address fails, so failover cannot "win" on another invented
    link and the stale answer these tests own is reproduced exactly.
    Real probe behaviour is covered by test_resolver_stage2.py."""
    if "media.example.test" in str(url or ""):
        return {"ok": True, "kind": "file", "mime": "video/mp4",
                "size": 123456, "resumable": True, "renditions": [],
                "failure": None}
    return {"ok": False, "kind": None, "mime": None, "size": None,
            "resumable": False, "renditions": [], "failure": "html_shell"}


class PublicEdgeHttpTests(FixtureMixin):
    @classmethod
    def setUpClass(cls):
        cls.saved_token = os.environ.get(TOKEN_ENV)
        os.environ[TOKEN_ENV] = OPERATOR_TOKEN
        cls.saved_state = os.environ.get(STATE_DB_ENV)
        cls.state_tmp = tempfile.TemporaryDirectory()
        os.environ[STATE_DB_ENV] = str(Path(cls.state_tmp.name) / "user_state.db")
        cls.public_server = viewer.make_server("127.0.0.1", 0, operator=False)
        cls.operator_server = viewer.make_server("127.0.0.1", 0, operator=True)
        for server in (cls.public_server, cls.operator_server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.public_port = cls.public_server.server_address[1]
        cls.operator_port = cls.operator_server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        for server in (cls.public_server, cls.operator_server):
            server.shutdown()
            server.server_close()
        if cls.saved_token is None:
            os.environ.pop(TOKEN_ENV, None)
        else:
            os.environ[TOKEN_ENV] = cls.saved_token
        if cls.saved_state is None:
            os.environ.pop(STATE_DB_ENV, None)
        else:
            os.environ[STATE_DB_ENV] = cls.saved_state
        cls.state_tmp.cleanup()

    def setUp(self):
        self.make_ledger()
        redact.limiter._buckets.clear()
        # The shipped default is free (launch plan Phase 0, G-1), and this
        # suite asserts the public edge's redirect behaviour for a free
        # viewer — not the gate, which has its own tests — so the fixture
        # declares the gate off explicitly anyway. A test that wanted the
        # gate on would flip it the way `enable_quality_gate` does.
        import admin_panel
        with sqlite3.connect(self.db_path) as conn:
            admin_panel._ensure_monetization(conn)
            conn.execute(
                "UPDATE app_remote_config SET feature_quality_gate = 0 "
                "WHERE id = 1")
            conn.commit()
        # Stage-2 gate: the resolver probes every candidate address over the
        # network, and this suite is offline (the fixture URLs are fake).
        # The probe and the Stage-1 backend classifier are network
        # boundaries, so they are stubbed here — a passing probe, no proven
        # backend — and the legacy branches run exactly as before the port.
        # The servers run in-process threads, so these module patches cover
        # the route calls too.
        self.stage2_probe_patch = patch.object(
            fast_fetch, "_stage2_probe",
            return_value={"ok": True, "kind": "file", "mime": "video/mp4",
                          "size": None, "resumable": True, "renditions": [],
                          "failure": None})
        self.stage2_probe_patch.start()
        self.stage1_backend_patch = patch.object(
            current_hosts, "classify_backend", return_value="unknown")
        self.stage1_backend_patch.start()
        # Serve-time verification (Player Fix v2) probes the resolved final
        # URL over the network too, through serve_verify._default_prober
        # (link_health.probe) — a third network boundary since the Stage-2
        # port, so it is stubbed here the same way. Without this stub the
        # suite's fake fixture URLs are really probed: a fast definite
        # failure (HTTP 404 for a fake file id) drops the band and the
        # stream endpoint 404s, while a slow timeout only poisons the batch
        # — which is why the suite passed on a slow box and failed on the
        # hosted runner (backend CI run 43264848697, 2 failures). The
        # verifier itself is covered by test_serve_verify.py; this suite
        # asserts the public edge, not the probe.
        import serve_verify
        self.serve_verify_probe_patch = patch.object(
            serve_verify, "_default_prober",
            return_value={"ok": True, "http_status": 200,
                          "protocol": "progressive",
                          "content_type": "video/mp4",
                          "size_bytes": 1024, "error": ""})
        self.serve_verify_probe_patch.start()

    def tearDown(self):
        self.serve_verify_probe_patch.stop()
        self.stage1_backend_patch.stop()
        self.stage2_probe_patch.stop()
        super().tearDown()
        redact.limiter._buckets.clear()

    def get(self, path, port, follow=False):
        url = f"http://127.0.0.1:{port}{path}"
        request = urllib.request.Request(url)
        if port == self.operator_port:
            request.add_header("Authorization", "Bearer " + OPERATOR_TOKEN)
        opener = urllib.request.build_opener() if follow else \
            urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, dict(response.headers), response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers), error.read().decode("utf-8")

    def public_json(self, path):
        status, headers, body = self.get(path, self.public_port)
        self.assertEqual(status, 200, body)
        return json.loads(body), headers

    def assert_no_provenance(self, payload, label):
        found = redact.provenance_keys(payload)
        self.assertEqual(found, [], f"{label} publishes provenance keys {found}")
        leaks = redact.is_clean(payload)
        self.assertEqual(leaks, [], f"{label} leaks provenance values: {leaks}")

    def public_detail(self, post_id):
        """`/api/v1/posts/{id}` answers inside a {"success", "data"} envelope."""
        envelope, _ = self.public_json(f"/api/v1/posts/{post_id}")
        return envelope["data"]

    def operator_detail(self, post_id):
        status, _, body = self.get(f"/api/v1/posts/{post_id}", self.operator_port)
        self.assertEqual(status, 200, body)
        return json.loads(body)["data"]

    def test_the_playback_counters_cannot_reach_the_production_ledger(self):
        """Every play this suite makes is counted by the real handler, into
        `accounts_api.state_db()`. If that ever resolves to the host's data disk
        again, the operator's playback totals become test traffic — so the pin is
        asserted, not assumed."""
        import accounts_api
        served = accounts_api.state_db()
        self.assertTrue(str(served).startswith(self.state_tmp.name),
                        "analytics wrote outside the test sandbox: " + str(served))
        self.get("/api/v1/stats", self.public_port)
        handle = redact.mint_token(self.source_id(self.post_id),
                                   viewer.signing_secret())
        self.get(f"/api/v1/stream?id={handle}&redirect=0", self.public_port)
        self.assertTrue(Path(self.state_tmp.name).exists())
        days = [row[0] for row in sqlite3.connect(str(served)).execute(
            "SELECT metric FROM usage_metric")]
        self.assertEqual(days, ["playback_start"],
                         "the sandbox ledger, and only it, carries the counts")

    def test_the_bulk_dump_is_operator_only(self):
        """`/api/data` returns every post in one response. Projected or not, that
        is a clone of the whole collection in a single request — and at 109k posts
        it is also a self-inflicted denial of service on this box. Clients use the
        paginated list, so the public port does not answer it at all."""
        status, _, body = self.get("/api/data", self.public_port)
        self.assertEqual(status, 404, body)

    def test_dashboard_stats_project_to_scale_without_naming_sites(self):
        """Checked where the panel is built: the public projection is an
        allowlist, and a key name can hide a site just as well as a value."""
        data = viewer.fetch_database_payload(full=False)
        self.assert_no_provenance(data, "dashboard payload")
        for key in list(data["stats"]):
            self.assertIn(key, redact.VIEWS["dashboard_stats"],
                          "the dashboard panel is an allowlist, not a deny-list")
        for hidden in ("vega_posts", "rog_posts", "ssr_posts", "kat_posts",
                       "star7_posts", "sitemap_vega", "by_site", "sites"):
            self.assertNotIn(hidden, data["stats"], f"{hidden} names a site")
            self.assertNotIn(hidden, data)
        self.assertTrue(data["posts"], "hiding provenance must not hide the catalog")
        self.assertTrue(data["posts"][0]["clean_title"].startswith("Example Film"))
        for needle in SENTINELS:
            self.assertNotIn(needle, json.dumps(data).lower())

    def test_post_list_and_detail_are_clean(self):
        posts, _ = self.public_json(f"/api/v1/posts?limit=20")
        self.assert_no_provenance(posts, "/api/v1/posts")
        detail = self.public_detail(self.post_id)
        self.assert_no_provenance(detail, "/api/v1/posts/{id}")
        self.assertNotIn("source_pages", detail)
        link = detail["releases"][0]["sources"][0]
        self.assertTrue(link["stream_id"], "the handle is what replaces the URL")
        self.assertNotIn("url", link)
        self.assertIn("/api/v1/stream?id=", link["play_url"])

    def test_m3u_is_our_playlist_not_the_upstreams(self):
        status, _, body = self.get(f"/api/m3u?id={self.post_id}", self.public_port)
        self.assertEqual(status, 200)
        self.assertIn("#EXTM3U", body)
        for line in body.splitlines():
            if line.startswith("#EXTINF"):
                self.assertNotIn("] ", line, "the bracketed hoster tag must be gone")
            if line and not line.startswith("#"):
                self.assertTrue(line.startswith("http://127.0.0.1:"), line)
                self.assertIn("/api/v1/stream?id=", line)
        for needle in SENTINELS:
            self.assertNotIn(needle, body.lower(), body)

    def test_stream_handle_redirects_and_reports_nothing_extra(self):
        detail = self.public_detail(self.post_id)
        handle = detail["releases"][0]["sources"][0]["stream_id"]
        status, headers, body = self.get(f"/api/v1/stream?id={handle}&redirect=0",
                                         self.public_port)
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        self.assert_no_provenance(payload, "stream redirect=0")
        self.assertTrue(payload["success"])
        self.assertEqual(payload["stream_id"], handle,
                         "the descriptor echoes the presented handle, it never "
                         "re-mints it (a fresh mint embeds a new expiry second "
                         "— Backend CI 44626688528)")
        self.assertNotIn("url", payload)
        # The 302 model: bytes go direct, so a capture shows the upstream host.
        # That is the accepted trade (documented in redact.py); the redirect itself
        # must still work, and must be reached by our handle alone.
        status, headers, _ = self.get(f"/api/v1/stream?id={handle}", self.public_port)
        self.assertEqual(status, 302)
        self.assertTrue(headers["Location"].startswith("https://pixeldrain.com/"))

    def make_stale_source(self, post_id):
        """Turn a fixture link into one the v1 resolver answers stale about:
        a temporary, non-bridge media URL with no hoster branch to re-resolve
        it. The resolver's legacy contract then returns ``success: True`` with
        the last known URL and ``stale: True`` — the answer the stream route
        must refuse. No socket is opened: the URL matches no known hoster."""
        sid = self.source_id(post_id)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE download_sources SET service = 'generic_cdn', "
                "source_url = 'https://media.example.test/film.mp4?token=old', "
                "final_url = 'https://media.example.test/film.mp4?token=old', "
                "is_temporary = 1, last_checked_at = NULL, expires_at = NULL, "
                "status = 'active' WHERE id = ?", (sid,))
            # Stage-2 failover would otherwise rescue this row from its
            # healthy sibling in the same post, so the fixture isolates
            # the row: the test is about what the resolver answers when
            # NOTHING can be re-resolved, not about the failover ladder.
            conn.execute(
                "DELETE FROM download_sources WHERE id IN ("
                "SELECT s.id FROM download_sources s "
                "JOIN releases r ON r.id = s.release_id "
                "WHERE r.post_id = ? AND s.id != ?)",
                (post_id, sid))
            conn.commit()
        return sid

    def test_a_stale_re_resolve_is_not_a_stream_redirect(self):
        """Audit critical 2: when re-resolve fails, the v1 resolver still says
        success and names the last URL, flagged stale. The stream route must not
        302 a player at it — an expired token is a broken playback, not a
        playback — and must answer the download route's refusal instead."""
        with patch.object(current_hosts, "probe_media", side_effect=_stage2_stale_fixture_probe):
            sid = self.make_stale_source(self.post_id)
            res = fast_fetch.resolve_live_source(sid)
            self.assertTrue(res["success"] and res.get("stale"),
                            "fixture must reproduce the v1 stale answer: " + str(res))
            handle = redact.mint_token(sid, viewer.signing_secret())
            status, headers, body = self.get(f"/api/v1/stream?id={handle}",
                                             self.public_port)
            self.assertEqual(status, 404, body)
            self.assertNotIn("Location", headers, "a stale URL must never be redirected to")
            self.assertEqual(json.loads(body),
                             {"success": False, "error": "no_playable_source",

                              "message": "That copy didn't play. Try another quality."})
            for needle in ("media.example.test", "token=old"):
                self.assertNotIn(needle, body, "the refusal must not quote the dead URL")

    def test_stale_refusal_covers_json_mode_and_shows_the_operator_the_truth(self):
        with patch.object(current_hosts, "probe_media", side_effect=_stage2_stale_fixture_probe):
            sid = self.make_stale_source(self.post_id)
            handle = redact.mint_token(sid, viewer.signing_secret())
            status, _, body = self.get(f"/api/v1/stream?id={handle}&redirect=0",
                                       self.public_port)
            self.assertEqual(status, 404, body)
            self.assertEqual(json.loads(body),
                             {"success": False, "error": "no_playable_source",

                              "message": "That copy didn't play. Try another quality."})
            status, _, body = self.get(f"/api/v1/stream?id={sid}", self.operator_port)
            self.assertEqual(status, 404, body)
            payload = json.loads(body)
            self.assertFalse(payload["success"])
            self.assertTrue(payload.get("stale"),
                            "healing reads the operator body; it must say stale")
            self.assertEqual(payload.get("url"),
                             "https://media.example.test/film.mp4?token=old")

    def make_demoted_source(self, post_id, verdict):
        """A link the ledger retired under a word the JIT used not to read.

        Permanent, with a media address rather than a hoster page behind it, so the
        only branch that can refuse it is the one keyed on ``download_sources.status``.
        No socket opens: the URL matches no known hoster."""
        sid = self.source_id(post_id)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE download_sources SET service = 'generic_cdn', "
                "source_url = 'https://media.example.test/film.mp4?token=old', "
                "final_url = 'https://media.example.test/film.mp4?token=old', "
                "is_temporary = 0, last_checked_at = NULL, expires_at = NULL, "
                "status = ? WHERE id = ?", (verdict, sid))
            # As in make_stale_source: isolate the row, or Stage-2
            # failover rescues it from its healthy sibling in the same
            # post and the test no longer measures the demoted row alone.
            conn.execute(
                "DELETE FROM download_sources WHERE id IN ("
                "SELECT s.id FROM download_sources s "
                "JOIN releases r ON r.id = s.release_id "
                "WHERE r.post_id = ? AND s.id != ?)",
                (post_id, sid))
            conn.commit()
        return sid

    def test_a_ledger_demoted_link_is_not_a_stream_redirect(self):
        """`broken`, `gone` and `unreachable` are as unplayable as `dead`, and the
        play route used to redirect at all three: `resolve_live_source` re-resolved
        only `dead`/`expired`, so a row retired under another of
        `tiers.UNPLAYABLE_STATES` took the cached branch and was 302-ed at its own
        stored address without one attempt to heal it. Retired means re-resolve, and
        a re-resolve with nothing to walk is the download route's refusal."""
        with patch.object(current_hosts, "probe_media", side_effect=_stage2_stale_fixture_probe):
            for verdict in ("broken", "gone", "unreachable"):
                with self.subTest(status=verdict):
                    sid = self.make_demoted_source(self.post_id, verdict)
                    res = fast_fetch.resolve_live_source(sid)
                    self.assertFalse(res["success"] and not res.get("stale"),
                                     f"a {verdict} link answered as a stream: {res}")
                    handle = redact.mint_token(sid, viewer.signing_secret())
                    code, headers, body = self.get(f"/api/v1/stream?id={handle}",
                                                   self.public_port)
                    self.assertEqual(code, 404, body)
                    self.assertNotIn("Location", headers,
                                     f"a link the ledger retired as {verdict} was redirected to")
                    self.assertEqual(json.loads(body),
                                     {"success": False, "error": "no_playable_source",

                                      "message": "That copy didn't play. Try another quality."})
                    for needle in ("media.example.test", "token=old"):
                        self.assertNotIn(needle, body, "the refusal must not quote the dead URL")

    # ---- audit critical 5: server-side 720p free cap ----------------------- #
    def enable_quality_gate(self):
        """Flip the operator's `feature_quality_gate` on for this ledger.
        The shipped default is off (launch plan Phase 0, G-1), so the flip
        stays explicit here: these tests prove the gate's behaviour, not the
        default, and an explicit flip keeps them green if the default ever
        moves again."""
        import admin_panel
        with sqlite3.connect(self.db_path) as conn:
            admin_panel._ensure_monetization(conn)
            conn.execute(
                "UPDATE app_remote_config SET feature_quality_gate = 1 "
                "WHERE id = 1")
            conn.commit()

    def test_the_shipped_default_is_free_until_the_operator_flips_it(self):
        """Launch plan Phase 0, G-1: the canonical default is OFF — the live
        catalog row, the panel v2 DDL, the published snapshot and the app
        default all say 0. A fresh ledger — no operator save, no explicit
        flip — must NOT refuse a free 1080p viewer, because a deployment
        that ships with the gate on locks premium quality until someone
        remembers to turn it off. The class fixture sets the gate off for
        its other tests, so this one deletes the row first:
        `_ensure_monetization` then re-seeds it, and the value it seeds is
        the default under test."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM app_remote_config WHERE id = 1")
            conn.commit()
        sid_1080 = self.source_id(self.post_id)
        self.assertIsNone(
            viewer.quality_gate_block_reason(sid_1080, {}, {}),
            "a fresh deployment must not gate premium quality by surprise")

    def test_the_quality_gate_refuses_premium_bands_for_free_viewers(self):
        """Audit critical 5: the 720p free cap lived only in the app — a
        signed handle alone bought 1080p bytes to anyone who skipped the
        client. With the operator flag on, both playback routes answer 402
        for a premium band, refuse before the resolver runs, and name nobody."""
        self.enable_quality_gate()
        handle = redact.mint_token(self.source_id(self.post_id),
                                   viewer.signing_secret())
        for path in (f"/api/v1/stream?id={handle}",
                     f"/api/v1/download?id={handle}"):
            status, headers, body = self.get(path, self.public_port)
            self.assertEqual(status, 402, f"{path}: {body}")
            self.assertNotIn("Location", headers,
                             "the refusal must not redirect anywhere")
            self.assertEqual(json.loads(body),
                             {"success": False,
                              "error": "premium_quality_requires_vip",
                              "message": "This quality needs VIP. A lower quality is included — try that instead."})
            for needle in SENTINELS:
                self.assertNotIn(needle, body.lower(), body)

    def test_gate_refusal_covers_redirect_zero_too(self):
        self.enable_quality_gate()
        handle = redact.mint_token(self.source_id(self.post_id),
                                   viewer.signing_secret())
        for route in ("stream", "download"):
            status, _, body = self.get(
                f"/api/v1/{route}?id={handle}&redirect=0", self.public_port)
            self.assertEqual(status, 402, f"{route}: {body}")
            self.assertEqual(json.loads(body),
                             {"success": False,
                              "error": "premium_quality_requires_vip",
                              "message": "This quality needs VIP. A lower quality is included — try that instead."})

    def test_the_gate_lets_720p_and_a_signed_vip_pass_through(self):
        self.enable_quality_gate()
        secret = viewer.signing_secret()
        sid_1080 = self.source_id(self.post_id)
        # A distinct clean_title, so it is its own release row: the two
        # shipped fixtures share a canonical key and merge into one ledger
        # release, which would silently test the same band twice.
        sid_720 = self.source_id(fast_fetch.save_scraped_data(
            media("somecdn.site", "https://somecdn.example/quiet-short/",
                  clean_title="Quiet Short", quality="720p")))
        self.assertIsNone(
            viewer.quality_gate_block_reason(sid_720, {}, {}),
            "720p is free even with the gate on")
        self.assertEqual(
            "premium_quality_requires_vip",
            viewer.quality_gate_block_reason(sid_1080, {}, {}))
        vip = redact.mint_vip_pass(time.time() + 300, secret)
        self.assertIsNone(
            viewer.quality_gate_block_reason(sid_1080, {}, {"vip": [vip]}),
            "a live signed pass unlocks the band")
        self.assertEqual(
            "premium_quality_requires_vip",
            viewer.quality_gate_block_reason(sid_1080, {},
                                             {"vip": ["not-a-pass"]}),
            "a typed vip=1 is not a purchase")
        handle = redact.mint_token(sid_1080, secret)
        status, _, body = self.get(f"/api/v1/stream?id={handle}&vip={vip}",
                                   self.public_port)
        self.assertNotEqual(status, 402, body)

    def test_the_operator_port_is_never_gated(self):
        """The loopback port is the healing and audit surface; a paywall
        boundary must not blind the person who owns the ledger. (The adult
        rule stays unconditional on both ports — different law, different
        failure mode.)"""
        self.enable_quality_gate()
        raw = self.source_id(self.post_id)
        for route in ("stream", "download"):
            status, _, body = self.get(f"/api/v1/{route}?id={raw}",
                                       self.operator_port)
            self.assertNotEqual(status, 402, f"{route}: {body}")

    def test_row_ids_are_not_addresses_the_public_can_walk(self):
        """`1..3,070,247` is every link we own. A caller who could use a bare row
        id would harvest the whole library without our API ever naming a hoster,
        so the public port answers the plain form with the same 400 it gives a
        corrupt token — and loopback keeps it, because that is the operator's
        debugging handle."""
        raw = self.source_id(self.post_id)
        for path in (f"/api/v1/stream?id={raw}", f"/api/v1/stream?id={raw}&redirect=0",
                     f"/api/v1/art?id={self.post_id}&k=poster"):
            status, _, _ = self.get(path, self.public_port)
            self.assertEqual(status, 400, f"{path} accepted a row id")
        handle = redact.mint_token(raw, viewer.signing_secret())
        status, _, _ = self.get(f"/api/v1/stream?id={handle}", self.public_port)
        self.assertIn(status, (200, 302), "the handle still works")
        status, _, _ = self.get(f"/api/v1/stream?id={raw}", self.operator_port)
        self.assertIn(status, (200, 302), "operator curl keeps the plain id")

    def test_art_handle_redirects_without_naming_the_image_host(self):
        posts, _ = self.public_json("/api/v1/posts?limit=20")
        target = [p for p in posts["results"] if p["id"] == self.second_id][0]
        ref = target["poster_url"]
        self.assertTrue(ref.startswith("http://127.0.0.1:") or ref.startswith("/api/v1/art"), ref)
        self.assertNotIn("hdhub4u", ref)
        status, headers, _ = self.get(ref.replace(f"http://127.0.0.1:{self.public_port}", ""),
                                      self.public_port)
        self.assertEqual(status, 302)
        self.assertIn("hdhub4u", headers["Location"],
                      "the redirect is where the upstream host legitimately appears")

    def test_adult_titles_are_indistinguishable_from_absent(self):
        posts, _ = self.public_json("/api/v1/posts?limit=50")
        self.assertNotIn(self.adult_id, [p["id"] for p in posts["results"]])
        status, _, body = self.get(f"/api/v1/posts/{self.adult_id}", self.public_port)
        self.assertEqual(status, 404, body)
        status, _, body = self.get(f"/api/m3u?id={self.adult_id}", self.public_port)
        self.assertEqual(status, 200)
        self.assertEqual(body.strip(), "", "empty, exactly like an unknown id")
        # A redirector addressed by a bare link id never sees the list, so it
        # needs the adult rule of its own.
        hidden_link = self.source_id(self.adult_id)
        status, _, _ = self.get(f"/api/v1/stream?id={hidden_link}", self.public_port)
        self.assertEqual(status, 400, "a raw row id is not a handle we handed out")
        handle = redact.mint_token(hidden_link, viewer.signing_secret())
        status, _, body = self.get(f"/api/v1/stream?id={handle}", self.public_port)
        self.assertEqual(status, 404, body)
        self.assertNotIn("Adult Diary", json.dumps(posts))
        art_handle = redact.mint_token(self.adult_id, viewer.signing_secret())
        status, _, _ = self.get(f"/api/v1/art?id={art_handle}&k=poster",
                                self.public_port)
        self.assertEqual(status, 404, "adult artwork must not redirect")
        self.assertEqual(self.one("SELECT is_18_plus FROM posts WHERE id = ?",
                                 (self.adult_id,))[0], 1,
                         "hidden is not deleted")

    def test_operator_only_routes_are_invisible_on_the_public_port(self):
        for path in ("/api/sitemap", "/api/fetch", "/api/heal", "/api/health-check",
                     "/api/v1/rules"):
            status, _, body = self.get(path, self.public_port)
            self.assertEqual(status, 404, f"{path} → {status} {body}")
            self.assertNotIn("pixeldrain", body)
            self.assertNotIn("gamerxyt", body)

    def test_the_bridge_table_is_served_only_on_the_operator_port(self):
        """`/api/v1/rules` hands a third party every hoster endpoint we unwrap —
        keeping it public is the exact hole the owner asked to close."""
        status, _, body = self.get("/api/v1/rules", self.operator_port)
        self.assertEqual(status, 200, body)
        self.assertIn("pixeldrain", json.loads(body)["services"])

    def test_dashboard_moves_to_the_operator_port(self):
        status, _, body = self.get("/", self.public_port)
        self.assertEqual(status, 200)
        for needle in SENTINELS:
            self.assertNotIn(needle, body.lower(), "the landing page is public")
        status, _, body = self.get("/", self.operator_port)
        self.assertEqual(status, 200)
        self.assertNotEqual(body, "", "the operator keeps the badge-bearing dashboard")

    def test_rate_limit_headers_and_429_on_the_public_port(self):
        _, headers, _ = self.get("/api/v1/stats", self.public_port)
        self.assertEqual(headers.get("RateLimit-Limit"), str(redact.BUCKET_LIMITS["reports"][0]))
        remaining = int(headers["RateLimit-Remaining"])
        _, headers2, _ = self.get("/api/v1/stats", self.public_port)
        self.assertEqual(int(headers2["RateLimit-Remaining"]), max(remaining - 1, 0))
        redact.limiter._buckets[("reports", "127.0.0.1")] = (0.0,
                                                            __import__("time").time())
        status, headers3, body = self.get("/api/v1/stats", self.public_port)
        self.assertEqual(status, 429, body)
        self.assertGreaterEqual(int(headers3["Retry-After"]), 1)
        self.assertEqual(json.loads(body)["error"], "rate_limited")

    def test_warm_presses_do_not_spend_the_play_budget(self):
        """Robo 501 (2026-11-14): 132 stream presses in 5 min drained the
        30/min play bucket before Play was tapped, so the player 429'd on a
        link that was alive. Warm presses (`redirect=0`) now pay the warm
        bucket: dozens of them leave the play budget untouched, and a drained
        play bucket still lets a warm press through while a real press 429s."""
        bogus = "bogus-handle"
        play_limit = viewer._play_limit_per_min()
        warm_targets = (f"/api/v1/stream?id={bogus}&redirect=0",
                        f"/api/v1/download?id={bogus}&redirect=0",
                        f"/api/v2/resolve/{bogus}?redirect=0")
        # 30 warm presses on each of the three warm shapes: none may 429,
        # and each must report the warm limit in its triple — 90 presses,
        # three times the play budget, without spending one play token.
        for _ in range(30):
            for target in warm_targets:
                status, headers, _ = self.get(target, self.public_port)
                self.assertNotEqual(status, 429, f"warm press {target} → 429")
                self.assertEqual(headers.get("RateLimit-Limit"),
                                 str(redact.BUCKET_LIMITS["warm"][0]),
                                 f"{target} reports the play limit, not warm's")
        # A real press still has its full play budget after all that warming.
        status, _, _ = self.get(f"/api/v1/stream?id={bogus}", self.public_port)
        self.assertNotEqual(status, 429, "a real press 429s after warm presses")
        # Drain play with real presses: the next real press 429s...
        for _ in range(play_limit - 1):
            self.get(f"/api/v1/stream?id={bogus}", self.public_port)
        status, _, body = self.get(f"/api/v1/stream?id={bogus}", self.public_port)
        self.assertEqual(status, 429, body)
        # ...while a warm press still goes through on the drained play bucket.
        status, _, _ = self.get(f"/api/v1/stream?id={bogus}&redirect=0",
                                self.public_port)
        self.assertNotEqual(status, 429, "warm press 429s on a drained play bucket")

    def test_art_presses_do_not_spend_the_play_budget(self):
        """Robo 501 re-test (2026-11-14): 4x 429 on art beside 9x 429 on
        stream in the same window — a grid painting dozens of posters
        shared play's 30/min budget, so a poster burst 429'd the next real
        Play. Art now pays its own 120/min bucket: dozens of posters leave
        the play budget untouched, and a drained art bucket still lets a
        warm press and a real press through while only art itself 429s."""
        art_handle = redact.mint_token(self.post_id, viewer.signing_secret())
        art_target = f"/api/v1/art?id={art_handle}&k=poster"
        art_limit = redact.BUCKET_LIMITS["art"][0]
        # 40 poster presses: none may 429, and each must report the art
        # limit in its triple — a grid's worth of posters, without spending
        # one play token.
        for _ in range(40):
            status, headers, _ = self.get(art_target, self.public_port)
            self.assertNotEqual(status, 429, f"art press {art_target} → 429")
            self.assertEqual(headers.get("RateLimit-Limit"), str(art_limit),
                             "art reports the play limit, not art's")
        # A real press still has its full play budget after all those posters.
        bogus = "bogus-handle"
        status, _, _ = self.get(f"/api/v1/stream?id={bogus}", self.public_port)
        self.assertNotEqual(status, 429, "a real press 429s after art presses")
        # A warm press is unaffected too — it never shared either bucket.
        status, _, _ = self.get(f"/api/v1/stream?id={bogus}&redirect=0",
                                self.public_port)
        self.assertNotEqual(status, 429, "a warm press 429s after art presses")
        # Drain art: the next poster press 429s...
        for _ in range(art_limit - 40):
            self.get(art_target, self.public_port)
        status, headers, body = self.get(art_target, self.public_port)
        self.assertEqual(status, 429, body)
        self.assertEqual(headers.get("RateLimit-Limit"), str(art_limit))
        # ...while a warm press and a real press still go through on the
        # drained art bucket.
        status, _, _ = self.get(f"/api/v1/stream?id={bogus}&redirect=0",
                                self.public_port)
        self.assertNotEqual(status, 429,
                            "warm press 429s on a drained art bucket")
        status, _, _ = self.get(f"/api/v1/stream?id={bogus}", self.public_port)
        self.assertNotEqual(status, 429,
                            "real press 429s on a drained art bucket")

    def test_the_operator_port_still_sees_everything(self):
        """The audit trail survives: same data, full provenance, loopback only."""
        status, _, body = self.get("/api/data", self.operator_port)
        self.assertEqual(status, 200, body)
        data = json.loads(body)
        self.assertIn("vegamovies", body, "operator mode is the audit surface")
        self.assertIn("pixeldrain", body)
        self.assertIn("vega_posts", data["stats"],
                      "the per-site count map is exactly what the public loses")
        detail = self.operator_detail(self.post_id)
        self.assertTrue(detail["source_pages"], "every page we scraped it from")
        self.assertEqual(detail["releases"][0]["sources"][0]["final_url"],
                         "https://pixeldrain.com/u/AbCdEf12")

    def test_public_payloads_still_play_the_whole_catalog(self):
        """Every link a public client can use is reachable by handle alone."""
        detail = self.public_detail(self.post_id)
        handles = [s["stream_id"] for r in detail["releases"] for s in r["sources"]]
        self.assertTrue(handles)
        for handle in handles:
            status, headers, _ = self.get(f"/api/v1/stream?id={handle}", self.public_port)
            self.assertIn(status, (200, 302), f"{handle} → {status}")

    def test_a_non_numeric_pager_is_answered_not_crashed(self):
        """`?page=abc` used to raise out of the handler and the edge gave 502."""
        for path in ("/api/v1/posts?page=abc", "/api/v1/posts?page=",
                     "/api/v1/posts?limit=abc", "/api/v1/posts?limit=-5",
                     "/api/v1/posts?limit=100000"):
            status, _, body = self.get(path, self.public_port)
            self.assertEqual(status, 200, f"{path} → {status}: {body[:120]}")
            payload = json.loads(body)
            self.assertGreaterEqual(payload["page"], 1, path)
            self.assertLessEqual(payload["limit"], 100, path)
            self.assertGreaterEqual(payload["limit"], 1, path)

    def test_an_absurd_page_is_refused_rather_than_walked(self):
        """The same invariant one notch further: depth is not a type error.

        `?page=999999999999999999999` is a well-formed number, and `bounded_int`
        brings it inside its own ceiling — but the offset it implies is a full-ledger
        walk. The edge now answers the refusal instead of running the scan. Still an
        answer, still never the 502 this pair of tests exists to pin; the window's
        boundary in both directions belongs to `test_edge_phase1.py`."""
        status, _, body = self.get("/api/v1/posts?page=999999999999999999999",
                                   self.public_port)
        self.assertEqual(status, 400, body[:120])
        payload = json.loads(body)
        self.assertIs(payload["success"], False)
        self.assertEqual(payload["error"], "page_beyond_range")
        self.assertGreaterEqual(payload["max_offset"], 1, "max_offset must be a number")


# ── 3. zero data loss: hiding must not break healing or the ledger ───────────

class AdultDenialOnBothPortsTests(FixtureMixin):
    """The invariant, walked over real HTTP on both ports.

    Stated once, because the code and `AGENTS.md` disagreed about it: **no public
    surface ever lists or plays a flagged row; the authenticated, loopback-only
    operator panel may show that a flagged row exists and what its flag is; and
    stream and download deny a flagged row even there.**

    Measured in production, the leak was not a missing guard — `redact.adult_clause`
    filtered every row it was given. It was a *second* row for the same work that
    nobody had flagged, so every guard answered "allowed" truthfully. These tests
    therefore pin both halves: the deny must be uniform, and the row-level law must
    be reconciled at the work's key.
    """

    @classmethod
    def setUpClass(cls):
        cls.saved_token = os.environ.get(TOKEN_ENV)
        os.environ[TOKEN_ENV] = OPERATOR_TOKEN
        cls.saved_state = os.environ.get(STATE_DB_ENV)
        cls.state_tmp = tempfile.TemporaryDirectory()
        os.environ[STATE_DB_ENV] = str(Path(cls.state_tmp.name) / "user_state.db")
        cls.public_server = viewer.make_server("127.0.0.1", 0, operator=False)
        cls.operator_server = viewer.make_server("127.0.0.1", 0, operator=True)
        for server in (cls.public_server, cls.operator_server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.public_port = cls.public_server.server_address[1]
        cls.operator_port = cls.operator_server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        for server in (cls.public_server, cls.operator_server):
            server.shutdown()
            server.server_close()
        if cls.saved_token is None:
            os.environ.pop(TOKEN_ENV, None)
        else:
            os.environ[TOKEN_ENV] = cls.saved_token
        if cls.saved_state is None:
            os.environ.pop(STATE_DB_ENV, None)
        else:
            os.environ[STATE_DB_ENV] = cls.saved_state
        cls.state_tmp.cleanup()

    def setUp(self):
        self.make_ledger()
        redact.limiter._buckets.clear()

    def tearDown(self):
        super().tearDown()
        redact.limiter._buckets.clear()

    def get(self, path, port):
        url = f"http://127.0.0.1:{port}{path}"
        request = urllib.request.Request(url)
        if port == self.operator_port:
            request.add_header("Authorization", "Bearer " + OPERATOR_TOKEN)
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8")

    def insert_twin(self, key, *, clean_title, year=2024, site="bolly4u",
                    url="https://bolly4u.example/adult-diary-hindi-download/"):
        """A ledger row that shares a work's key and was never flagged — the exact
        production shape: hindilinks4u's `4-play_2021` served while filmyhit's
        flagged copy of the same film was hidden."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO posts (url, slug, title, clean_title, year, content_type,"
                " source_site, is_18_plus, canonical_key)"
                " VALUES (?, ?, ?, ?, ?, 'movie', ?, 0, ?)",
                (url, url.rstrip("/").split("/")[-1], f"{clean_title} ({year})",
                 clean_title, year, site, key))
        return url

    def public_titles(self, query=""):
        path = "/api/v1/posts?limit=50"
        if query:
            path += "&q=" + urllib.parse.quote(query)
        status, body = self.get(path, self.public_port)
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        return payload["total"], [row["id"] for row in payload["results"]]

    # ── the deny must be uniform ────────────────────────────────────────────

    def test_stream_and_download_deny_a_flagged_link_on_the_operator_port_too(self):
        hidden_link = self.source_id(self.adult_id)
        handle = redact.mint_token(hidden_link, viewer.signing_secret())
        # A bare row id is not an address the public port accepts at all (400), so the
        # uniform-404 claim is made about handles on both ports and about the raw id on
        # the port that does take it.
        for path in (f"/api/v1/stream?id={handle}", f"/api/v1/download?id={handle}"):
            for label, port in (("public", self.public_port),
                                ("operator", self.operator_port)):
                status, body = self.get(path, port)
                self.assertEqual(status, 404, f"{label} {path} -> {status} {body}")
                self.assertEqual(json.loads(body), {"success": False, "error": "not_found"},
                                 f"{label} {path} explained the denial")
                self.assertNotIn("18+", body)
                self.assertNotIn("Adult Diary", body)
                self.assertNotIn("gamerxyt", body, f"{label} {path} named the hoster")

        status, body = self.get(f"/api/v1/stream?id={hidden_link}", self.operator_port)
        self.assertEqual(status, 404, body)
        self.assertEqual(json.loads(body), {"success": False, "error": "not_found"})

    def test_a_safe_link_still_plays_on_the_operator_port(self):
        """The denial is the adult rule, not a broken route: prove the same call
        succeeds for an unflagged link, or a regression that 404s everything would
        pass every test above."""
        link = self.source_id(self.post_id)
        # Offline fixture: stub the Stage-2 probe (pass) and Stage-1
        # dispatch (no proven backend) so the legacy pixeldrain branch
        # serves the fixture address without touching the network.
        with patch.object(
                fast_fetch, "_stage2_probe",
                return_value={"ok": True, "kind": "file", "mime": "video/mp4",
                              "size": None, "resumable": True, "renditions": [],
                              "failure": None}), \
             patch.object(current_hosts, "classify_backend",
                          return_value="unknown"):
            status, _ = self.get(f"/api/v1/stream?id={link}", self.operator_port)
        self.assertIn(status, (200, 302), "operator debugging handle still works")

    def test_the_flagged_work_is_indistinguishable_from_absent_everywhere_public(self):
        total, ids = self.public_titles()
        self.assertNotIn(self.adult_id, ids)
        self.assertNotIn("Adult Diary", json.dumps(self.get("/api/v1/posts?limit=50",
                                                             self.public_port)[1]))
        status, body = self.get(f"/api/v1/posts/{self.adult_id}", self.public_port)
        self.assertEqual(status, 404, body)
        status, body = self.get(f"/api/m3u?id={self.adult_id}", self.public_port)
        self.assertEqual(status, 200)
        self.assertNotIn("#EXTINF", body, "a playlist may not carry one playable entry")

    # ── the operator panel may see the flag, and only the operator ───────────

    def test_the_bulk_dump_is_unreachable_from_the_public_port(self):
        status, _ = self.get("/api/data", self.public_port)
        self.assertEqual(status, 404, "the panel that shows the flag is not public")

    def test_the_operator_panel_lists_the_flagged_row_and_its_badge_data(self):
        # `stats=full` because this test is about the rows and the badge, and the
        # panel's default counters are the projection's stamp (null without one).
        status, body = self.get("/api/data?stats=full", self.operator_port)
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        listed = {row["id"]: row for row in payload["posts"]}
        self.assertIn(self.adult_id, listed,
                      "the audit surface must not pretend the row does not exist")
        self.assertEqual(int(listed[self.adult_id]["is_18_plus"]), 1)
        self.assertEqual(int(payload["stats"]["posts_adult"]), 1)
        self.assertEqual(int(payload["stats"]["posts_count"]),
                         self.one("SELECT COUNT(*) AS n FROM posts")["n"],
                         "the operator's scale counts every row it owns, flagged or not")

    def test_the_non_operator_payload_still_excludes_the_flagged_row(self):
        payload = viewer.fetch_database_payload(full=False)
        self.assertNotIn(self.adult_id, [row["id"] for row in payload["posts"]])

    # ── the row-level law reconciled at the work's key ──────────────────────

    def test_the_search_route_stops_serving_the_unflagged_twin_once_reconciled(self):
        key = self.one("SELECT canonical_key FROM posts WHERE id = ?",
                       (self.adult_id,))["canonical_key"]
        self.insert_twin(key, clean_title="Adult Diary")

        # The exposure, reproduced: every guard answers truthfully, because the row
        # the list filters was legitimately never flagged.
        total, ids = self.public_titles(query="Adult Diary")
        self.assertEqual(total, 1, "fixture failed to reproduce the measured leak")

        flipped = fast_fetch.reconcile_key_adult(self.db_path)
        self.assertEqual(flipped, 1)

        total, ids = self.public_titles(query="Adult Diary")
        self.assertEqual(total, 0)
        self.assertEqual(ids, [])
        total, _ = self.public_titles()
        self.assertEqual(total, self.one(
            "SELECT COUNT(*) AS n FROM posts WHERE COALESCE(is_18_plus, 0) = 0")["n"],
            "the unflagged fixture films stay listed")

    def test_the_merge_time_fold_hides_a_shared_key_twin_from_list_search_and_play(self):
        """Two titles, one `canonical_key`, one flagged: after reconciliation the public
        API serves neither — list, search, or stream.

        The reconciliation is the one a merge runs (`reconcile_adult_on_merge`), not a
        raw key-level MAX read at request time: a read-time MAX would also hide the twin
        of a flag no rule can reproduce, which is the 407-works regression pinned by the
        next test.
        """
        key = self.one("SELECT canonical_key FROM posts WHERE id = ?",
                       (self.adult_id,))["canonical_key"]
        twin_url = self.insert_twin(key, clean_title="Adult Diary")
        twin_id = self.one("SELECT id FROM posts WHERE url = ?", (twin_url,))["id"]
        with sqlite3.connect(self.db_path) as conn:
            release_id = conn.execute(
                "INSERT INTO releases (post_id, release_title, quality, source_site)"
                " VALUES (?, 'Adult Diary 720p', '720p', 'bolly4u')", (twin_id,)).lastrowid
            link_id = conn.execute(
                "INSERT INTO download_sources (release_id, service, resource_id,"
                " source_url, final_url) VALUES (?, 'pixeldrain', 'twin',"
                " 'https://bolly4u.example/dl/twin', 'https://pixeldrain.com/u/twin')",
                (release_id,)).lastrowid

        total, ids = self.public_titles(query="Adult Diary")
        self.assertEqual((total, ids), (1, [twin_id]),
                         "fixture failed to reproduce the shared-key exposure")
        self.assertFalse(redact.link_is_adult(link_id, self.db_path))

        with fast_fetch.get_db() as conn:
            folded = fast_fetch.apply_corroborated_adult_fold(
                conn, fast_fetch.corroborated_adult_exposures(conn))
        self.assertEqual(folded, 1)

        total, ids = self.public_titles(query="Adult Diary")
        self.assertEqual((total, ids), (0, []), "search still served the twin")
        total, ids = self.public_titles()
        self.assertNotIn(twin_id, ids, "the general list still served the twin")
        self.assertTrue(redact.link_is_adult(link_id, self.db_path),
                        "the folded row's link must not play")
        self.assertEqual(
            self.one("SELECT COUNT(*) AS n FROM adult_fold_journal")["n"], 1,
            "the flip must be journalled so --undo can reverse it")

    def test_an_asserted_only_flag_never_hides_its_twin(self):
        """The 407-works boundary, on the public surface.

        A stored flag that `is_adult_title()` cannot reproduce is a review candidate,
        not evidence: propagating it is how a catalog-wide MAX hid 407 mainstream works
        (measured 2026-10-30). The twin stays listed until the flag itself is resolved.
        """
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO posts (url, slug, title, clean_title, year, content_type,"
                " source_site, is_18_plus, canonical_key)"
                " VALUES (?, ?, ?, ?, 2014, 'movie', ?, 1, ?)",
                ("https://ssrmovies.example/nenokkadine", "nenokkadine",
                 "1 - Nenokkadine (2014) South Indian Hindi Dubbed",
                 "1 - Nenokkadine", "ssrmovies", "1-nenokkadine-2014"))
            conn.execute(
                "INSERT INTO posts (url, slug, title, clean_title, year, content_type,"
                " source_site, is_18_plus, canonical_key)"
                " VALUES (?, ?, ?, ?, 2014, 'movie', ?, 0, ?)",
                ("https://moviezguru.example/nenokkadine", "nenokkadine-copy",
                 "1 - Nenokkadine (2014)", "1 - Nenokkadine", "moviezguru",
                 "1-nenokkadine_2014"))
        total, ids = self.public_titles(query="Nenokkadine")
        self.assertEqual(total, 1, "fixture: the disputed twin is public")

        with fast_fetch.get_db() as conn:
            folded = fast_fetch.apply_corroborated_adult_fold(
                conn, fast_fetch.corroborated_adult_exposures(conn))
        self.assertEqual(folded, 0, "an unreproducible flag must propagate to nobody")
        total, _ = self.public_titles(query="Nenokkadine")
        self.assertEqual(total, 1, "the twin was hidden on evidence the rule rejects")

    def test_a_second_site_cannot_write_a_public_copy_of_a_hidden_work(self):
        """The same film from another site lands on the flagged row, so the ingest
        path cannot re-create the exposure the backfill closed."""
        post_id = fast_fetch.save_scraped_data(
            media("moviesmela", "https://moviesmela.example/adult-diary-episodes/",
                  clean_title="Adult Diary", adult=0))
        self.assertEqual(post_id, self.adult_id,
                         "one work identity, one row — a page slug is not the identity")
        self.assertEqual(int(self.one(
            "SELECT is_18_plus FROM posts WHERE id = ?", (post_id,))["is_18_plus"]), 1,
            "an unflagged page cannot clear the flag the work already carries")
        self.assertEqual(self.public_titles(query="Adult Diary")[0], 0)

    def test_a_key_with_two_rows_refuses_an_arbitrary_merge(self):
        """The safety rule that predates this fix, kept honest: two rows sharing a
        key is an ambiguous identity, so the ingest raises instead of picking one and
        quietly making a third public copy."""
        key = self.one("SELECT canonical_key FROM posts WHERE id = ?",
                       (self.adult_id,))["canonical_key"]
        self.insert_twin(key, clean_title="Adult Diary")
        with self.assertRaises(ValueError):
            fast_fetch.save_scraped_data(
                media("moviesmela", "https://moviesmela.example/adult-diary-episodes/",
                      clean_title="Adult Diary", adult=0))
        rows = self.one("SELECT COUNT(*) AS n FROM posts")["n"]
        self.assertEqual(rows, 3, "the refused write added no row")


class ZeroDataLossTests(FixtureMixin):
    def setUp(self):
        self.make_ledger()

    def test_the_ledger_keeps_everything_the_public_stops_showing(self):
        row = self.one("SELECT source_site, url FROM posts WHERE id = ?", (self.post_id,))
        self.assertEqual(row["source_site"], "vegamovies")
        self.assertIn("vegamovies", row["url"])
        src = self.one("SELECT s.service, s.source_name, s.final_url, s.source_url, "
                       "s.resource_id FROM download_sources s "
                       "JOIN releases r ON r.id = s.release_id WHERE r.post_id = ?",
                       (self.post_id,))
        self.assertEqual(src["service"], "pixeldrain")
        self.assertIn("pixeldrain", src["final_url"])
        self.assertTrue(src["source_url"])
        rel = self.one("SELECT release_title, source_site, intermediate_url FROM releases "
                       "WHERE post_id = ?", (self.post_id,))
        self.assertEqual(rel["source_site"], "vegamovies")
        self.assertIn("vegamovies", rel["intermediate_url"])
        self.assertIn("pixeldrain", rel["release_title"].lower())
        self.assertIn("vegamovies", self.one(
            "SELECT title FROM posts WHERE id = ?", (self.post_id,))["title"].lower())

    def test_the_resolver_still_produces_a_real_url_for_our_own_handle(self):
        # Offline fixture: stub the Stage-2 probe (pass) and Stage-1
        # dispatch (no proven backend) so the legacy pixeldrain branch
        # serves the fixture address without touching the network.
        with patch.object(
                fast_fetch, "_stage2_probe",
                return_value={"ok": True, "kind": "file", "mime": "video/mp4",
                              "size": None, "resumable": True, "renditions": [],
                              "failure": None}), \
             patch.object(current_hosts, "classify_backend",
                          return_value="unknown"):
            resolved = fast_fetch.resolve_live_source(self.source_id(self.post_id))
        self.assertTrue(resolved["success"], resolved)
        self.assertIn("pixeldrain", resolved["url"])

    def test_projection_publishes_the_same_catalog_minus_provenance(self):
        """The v2 read model must be clean *before* scrub, not because of it."""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            catalog_v2.project(conn, verbose=False)
            browse = catalog_api.browse(conn, limit=50)
            self.assertEqual(redact.scrub(browse), browse,
                             "scrub should be a no-op on our own builders")
            self.assert_no_provenance(browse, "browse")
            work_id = browse["items"][0]["id"]
            detail = catalog_api.work_detail(conn, work_id=work_id)
            self.assertEqual(redact.scrub(detail), detail)
            self.assert_no_provenance(detail, "work_detail")
            release_id = detail["prints"][0]["release_id"]
            bundle = catalog_api.play_bundle(conn, release_id=release_id)
            self.assertEqual(redact.scrub(bundle), bundle,
                             "the failover ladder must not name a hoster either")
            self.assert_no_provenance(bundle, "play_bundle")
            self.assertTrue(bundle["candidates"], "and it must still hand out links")
            for link in bundle["candidates"]:
                self.assertTrue(link["stream_id"])
        finally:
            conn.close()

    def assert_no_provenance(self, payload, label):
        self.assertEqual(redact.provenance_keys(payload), [], label)
        self.assertEqual(redact.is_clean(payload, redact.site_needles(self.db_path)),
                         [], f"{label} leaks a known site or hoster name")

    def test_a_random_handle_that_spells_a_brand_is_not_a_leak(self):
        # A stream_id is base64 noise, and noise collides: on the real catalog the
        # only "site name" inside the quality ladder was a handle spelling `gmpg`.
        # Masking handles stops the scan crying wolf without hiding a real one.
        handle = redact.mint_token(4242, "test-secret")
        self.assertFalse(redact.is_clean(
            {"link": {"stream_id": handle,
                      "play_url": f"http://our.box/api/v1/stream?id={handle}"}}),
            "an opaque handle must not read as provenance")
        spelled = redact.minted_values({"link": {"stream_id": handle}})
        self.assertIn(handle, spelled)
        # A brand that is actually in the text still trips it.
        self.assertTrue(redact.is_clean({"label": "vegamovies Watch Online"},
                                        needles=["vegamovies"]))


class DisplayTitleTests(unittest.TestCase):
    """Audit #4/#26/#27/#6/#19/#16: clean display titles, ratings, /PLOT.

    The ledger keeps the raw scraped text (Zero Data Loss); the projection
    is what the app renders, so these assertions live on `project()`.
    """

    def _row(self, **overrides):
        row = {"id": 79874,
               "title": "Download Salaar - Part 1 (2023) Multi Audios "
                        "[Tel + Tam + Mal + Kan] NF WeB-DL 480p [700MB]",
               "clean_title": "Salaar - Part 1 (2023) Multi Audios "
                              "[Tel + Tam + Mal + Kan] NF WeB-DL",
               "year": 2023, "industry": "Hollywood",
               "imdb_rating": "8.6", "synopsis": "A hero returns.",
               "genres": "[\"Action\"]"}
        row.update(overrides)
        return redact.project(row, "post_brief")

    def test_filename_becomes_clean_display_title(self):
        out = self._row()
        self.assertEqual(out["display_title"], "Salaar: Part 1")
        # The stored columns are untouched — the app reads display_title.
        self.assertIn("Multi Audios", out["clean_title"])

    def test_part_number_folds_to_colon_form(self):
        out = self._row(clean_title="Salaar – 1 – Ceasefire",
                        title="Salaar – 1 – Ceasefire")
        self.assertEqual(out["display_title"], "Salaar: Part 1 – Ceasefire")

    def test_clean_title_survives_unchanged(self):
        out = self._row(clean_title="Salaar: Part 1 – Ceasefire",
                        title="Salaar: Part 1 – Ceasefire")
        self.assertEqual(out["display_title"], "Salaar: Part 1 – Ceasefire")

    def test_rating_100_becomes_10(self):
        out = self._row(imdb_rating="100")
        self.assertEqual(out["imdb_rating"], "10.0")

    def test_rating_25_becomes_2_5(self):
        out = self._row(imdb_rating="25")
        self.assertEqual(out["imdb_rating"], "2.5")

    def test_rating_over_100_clamps_to_10(self):
        out = self._row(imdb_rating="1000")
        self.assertEqual(out["imdb_rating"], "10.0")

    def test_rating_missing_or_invalid_hides(self):
        self.assertIsNone(self._row(imdb_rating=None)["imdb_rating"])
        self.assertIsNone(self._row(imdb_rating="")["imdb_rating"])
        self.assertIsNone(self._row(imdb_rating="abc")["imdb_rating"])
        self.assertIsNone(self._row(imdb_rating="0")["imdb_rating"])

    def test_rating_8_6_unchanged(self):
        self.assertEqual(self._row(imdb_rating="8.6")["imdb_rating"], "8.6")

    def test_unknown_industry_hides(self):
        self.assertIsNone(self._row(industry="Unknown")["industry"])
        self.assertIsNone(self._row(industry="unknown")["industry"])
        self.assertEqual(self._row(industry="Hollywood")["industry"],
                         "Hollywood")

    def test_plot_marker_stripped_from_synopsis(self):
        self.assertEqual(self._row(synopsis="/PLOT:")["synopsis"], "")
        self.assertEqual(
            self._row(synopsis="/PLOT:\nThe story of a hero.")["synopsis"],
            "The story of a hero.")
        self.assertEqual(
            self._row(synopsis="A real plot.")["synopsis"], "A real plot.")

    def test_no_served_string_starts_with_slash(self):
        for synopsis in ("/PLOT:", "/PLOT: text", "/CAST\ntext"):
            out = self._row(synopsis=synopsis)
            self.assertFalse(out["synopsis"].startswith("/"),
                             out["synopsis"])

    def test_display_title_in_detail_view_too(self):
        row = {"id": 79874,
               "title": "Download Salaar - Part 1 (2023) Multi Audios [Tel + Tam + Mal + Kan] NF WeB-DL",
               "clean_title": "Salaar - Part 1 (2023) Multi Audios [Tel + Tam + Mal + Kan] NF WeB-DL",
               "year": 2023, "imdb_rating": "100", "synopsis": "/PLOT:",
               "industry": "Unknown", "cast_names": "[]"}
        out = redact.project(row, "post_detail")
        self.assertEqual(out["display_title"], "Salaar: Part 1")
        self.assertEqual(out["imdb_rating"], "10.0")
        self.assertIsNone(out["industry"])


class TitleCleanWorkGroupTests(unittest.TestCase):
    """Audit #38: one work, filed eight ways, is one search group."""

    _SALAAR = [
        {"id": 143282, "clean_title": "Salaar Cease Fire", "year": 2023,
         "content_type": "movie", "release_count": 1, "source_count": 3},
        {"id": 131928, "clean_title": "Salaar – 1 – Ceasefire", "year": 2024,
         "content_type": "movie", "release_count": 2, "source_count": 2},
        {"id": 110224, "clean_title": "Salaar: Part 1 – Ceasefire",
         "year": 2023, "content_type": "movie", "release_count": 3,
         "source_count": 6},
        {"id": 79881, "clean_title": "Salaar", "year": 2023,
         "content_type": "movie", "release_count": 3, "source_count": 14},
        {"id": 79874,
         "clean_title": "Salaar - Part 1 (2023) Multi Audios "
                        "[Tel + Tam + Mal + Kan] NF WeB-DL",
         "year": 2023, "content_type": "movie", "release_count": 3,
         "source_count": 14},
        {"id": 48133, "clean_title": "Salaar Part 1 Ceasefire", "year": 2023,
         "content_type": "movie", "release_count": 2, "source_count": 5},
        {"id": 20207, "clean_title": "Salaar Cease Fire Part 1)",
         "year": 2023, "content_type": "movie", "release_count": 1,
         "source_count": 2},
        {"id": 12924, "clean_title": "Salaar Part 1 Ceasefire", "year": 2023,
         "content_type": "movie", "release_count": 2, "source_count": 4},
    ]

    def test_salaar_rows_are_one_group(self):
        groups = title_clean.group_work_rows(list(self._SALAAR))
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 8)
        # Most prints+mirrors stands for the work.
        self.assertEqual(title_clean.representative(groups[0])["id"], 79881)

    def test_remakes_keep_their_own_groups(self):
        rows = list(self._SALAAR) + [
            {"id": 998, "clean_title": "Avatar", "year": 2009,
             "content_type": "movie", "release_count": 5, "source_count": 9},
            {"id": 999, "clean_title": "Avatar: The Way of Water",
             "year": 2022, "content_type": "movie", "release_count": 5,
             "source_count": 9},
            {"id": 555, "clean_title": "Dune", "year": 2021,
             "content_type": "movie", "release_count": 4, "source_count": 8},
            {"id": 554, "clean_title": "Dune: Part Two", "year": 2024,
             "content_type": "movie", "release_count": 4, "source_count": 8},
        ]
        groups = title_clean.group_work_rows(rows)
class MegaDescriptorProvenanceTests(unittest.TestCase):
    """Client-side decrypt (mega): the descriptor's new field names are
    not provenance — the public-edge sweep must never flag them, and the
    descriptor itself must pass `assert_clean`."""

    def test_mega_field_names_are_not_provenance_keys(self):
        for key in ("decrypt", "decrypt_node_id", "decrypt_key"):
            self.assertNotIn(key, redact.PROVENANCE)

    def test_a_mega_descriptor_passes_assert_clean(self):
        descriptor = {
            "success": True,
            "stream_id": "opaque-handle",
            "kind": "url",
            "mime_type": "video/x-matroska",
            "file_size_bytes": 944948612,
            "resumable": True,
            "expires_in": 3600.0,
            "decrypt": "aes-ctr",
            "decrypt_node_id": "78QnEaBK",
            "decrypt_key": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        }
        redact.assert_clean(descriptor)


class TempDirCleanupRetryTests(unittest.TestCase):
    """The tearDown retry: a transient OSError is retried, a permanent one raises."""

    def test_transient_directory_not_empty_is_retried(self):
        calls = {"n": 0}

        class FlakyDir:
            def cleanup(self):
                calls["n"] += 1
                if calls["n"] < 3:
                    raise OSError(39, "Directory not empty")

        _cleanup_temp_dir(FlakyDir(), attempts=5, delay=0)
        self.assertEqual(calls["n"], 3)

    def test_permanent_failure_still_raises_after_attempts(self):
        class StuckDir:
            def cleanup(self):
                raise OSError(39, "Directory not empty")

        with self.assertRaises(OSError):
            _cleanup_temp_dir(StuckDir(), attempts=3, delay=0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
