#!/usr/bin/env python3
"""
test_themoviebox_detail_api.py — the detail-API parser, offline.

Every fixture is the shape measured on 2026-10-30 from
``GET https://h5-api.aoneroom.com/wefeed-h5api-bff/detail?subjectId=2835060171381039112``
(200, ~39 KB, no credential) and from the same work's HTML detail page. No socket
is opened and no file is read from the repository.

What this suite pins, and the measured gap behind each rule:

* ``stars[]`` is where cast and crew live, and they are only distinguishable by
  ``character`` ("Director"/"Writer") and ``staffType`` (2/3); a person repeats
  once per season, so entries are de-duplicated by ``staffId``. The old parser
  read ``cast``/``actors``, saw neither, and stored NULL — while the payload
  carried 25 actors and 33 directors for this one series.
* ``dubs[]`` mixes audio with subtitles and says which via ``type`` (0/1), and
  ``subject.subtitles`` is a separate blob. Joining them erased the distinction.
* ``subject.stills`` is one image object, not a list, and it is the only wide
  image the site publishes — so an accepting-only-lists reader stored NULL
  ``backdrop_url``.
* ``seasons`` was computed before the declared renditions became releases, so a
  series whose only releases are declared stored ``seasons = NULL`` while its
  twenty releases each named a season.
* ``metadata.keyWords`` is a real field; when populated it must land somewhere.
* the trailer stays evidence, never a source, exactly as on the HTML path.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import import_themoviebox as mb  # noqa: E402
from test_themoviebox_import import devalue, nuxt_script  # noqa: E402
from test_themoviebox_links import CAPTURED_RESOURCE  # noqa: E402

DETAIL_URL = "https://themoviebox.xyz/detail/prison-break-mdR9oayBqn3"
COVER_URL = "https://pbcdnw.aoneroom.com/image/2026/03/30/aeeb26089be96a60bfce118097010f66.jpg"
STILL_URL = "https://pbcdnw.aoneroom.com/image/2023/03/23/842485cf90c16ec0df3930f9fd67c7e2.jpg"
TRAILER_URL = ("https://macdn.aoneroom.com/media/vone/2024/04/10/"
               "3cbde8714064faad7349794f2c8b8510-sd.mp4")
SYNOPSIS = ("A structural engineer installs himself in a prison he helped design, "
            "in order to save his falsely accused brother from a death sentence.")

#: Copied from the live answer. ``character``/``staffType`` are the only split
#: between actors and crew, and one person is listed twice under two spellings.
STARS = [
    {"staffId": "3458334022269557608", "staffType": 2,
     "name": "Bobby Roth", "character": "Director"},
    {"staffId": "7044494252390648312", "staffType": 2,
     "name": "Kevin Hooks", "character": "Director"},
    {"staffId": "9000000000000000001", "staffType": 2,
     "name": "Dwight H. Little", "character": "Director"},
    {"staffId": "9000000000000000002", "staffType": 3,
     "name": "Paul T. Scheuring", "character": "Writer"},
    {"staffId": "9000000000000000003", "staffType": 3,
     "name": "Nick Santora", "character": "Writer"},
    {"staffId": "1000000000000000001", "staffType": 1,
     "name": "Dominic Purcell", "character": "Lincoln Burrows"},
    {"staffId": "1000000000000000001", "staffType": 1,
     "name": "Dominic Purcell", "character": "Lincoln 'Linc' Burrows"},
    {"staffId": "1000000000000000002", "staffType": 1,
     "name": "Wentworth Miller", "character": "Michael Scofield"},
    {"staffId": "1000000000000000003", "staffType": 1,
     "name": "Sarah Wayne Callies", "character": "Sara Tancredi"},
    {"staffId": "1000000000000000004", "staffType": 1,
     "name": "Robert Knepper", "character": "Theodore 'T-Bag' Bagwell"},
]

SUBJECT = {
    "subjectId": "2835060171381039112",
    "subjectType": 2,
    "title": "Prison Break S1-S5",
    "description": SYNOPSIS,
    "releaseDate": "2005-08-29",
    "duration": 0,
    "genre": "Action,Crime,Drama",
    "cover": {"url": COVER_URL, "width": 513, "height": 755},
    "countryName": "United States",
    "imdbRatingValue": "8.3",
    "subtitles": "English,Español,Français,हिन्दी,中文",
    "hasResource": True,
    "trailer": {"videoAddress": {"url": TRAILER_URL, "duration": 126,
                                 "width": 848, "height": 476}},
    "detailPath": "prison-break-mdR9oayBqn3",
    "staffList": [],
    "stills": {"url": STILL_URL, "width": 1280, "height": 720},
    "postTitle": "Awesome!!!!!!!",
    "season": 0,
    "dubs": [
        {"lanName": "Original Audio", "lanCode": "en", "original": True, "type": 0},
        {"lanName": "French dub", "lanCode": "fr", "original": False, "type": 0},
        {"lanName": "Russian dub", "lanCode": "ru", "original": False, "type": 0},
        {"lanName": "Arabic sub", "lanCode": "ar", "original": False, "type": 1},
        {"lanName": "Indonesian sub", "lanCode": "id", "original": False, "type": 1},
    ],
    "accessStrategy": None,
    "webHighRisk": False,
    "isPornographic": False,
}
METADATA = {"title": "Prison Break", "description": SYNOPSIS,
            "keyWords": "", "image": COVER_URL}
DATA = {
    "subject": SUBJECT,
    "stars": STARS,
    "resource": CAPTURED_RESOURCE,
    "metadata": METADATA,
    "postList": {"pager": {"hasMore": True, "nextPage": "1"},
                 "items": [{"postId": "1", "title": "", "content": "hi"}]},
}
PAYLOAD = {"code": 0, "message": "ok", "data": DATA}

# The download API's answer for one (se, ep): captions live here, not in
# the play API — measured 2026-12-09 on Prison Break S1E1.
DOWNLOAD_PAYLOAD = {"code": 0, "message": "ok", "data": {
    "captions": [
        {"id": "c1", "lan": "en", "lanName": "English", "delay": 0,
         "size": 12345,
         "url": "https://cacdn.hakunaymatata.com/subtitle/en.srt?sig=x"},
        {"id": "c2", "lan": "es", "lanName": "Spanish", "delay": 0,
         "size": 23456,
         "url": "https://cacdn.hakunaymatata.com/subtitle/es.srt?sig=y"},
    ],
    "downloads": [
        {"resolutions": "1080", "vipLocked": True},
        {"resolutions": "720", "vipLocked": False},
    ],
}}


def record_for(payload=PAYLOAD) -> dict:
    records = mb.parse_detail_api(payload, DETAIL_URL)
    assert len(records) == 1, records
    return records[0]


class DetailApiRecordTests(unittest.TestCase):
    def test_the_subject_fields_are_read(self):
        record = record_for()
        self.assertEqual(record["title"], "Prison Break S1-S5")
        self.assertEqual(record["year"], 2005)
        self.assertEqual(record["media_type"], "series")
        self.assertEqual(record["poster_url"], COVER_URL)
        self.assertEqual(record["synopsis"], SYNOPSIS)
        self.assertEqual(record["genres"], "Action,Crime,Drama")
        self.assertEqual(record["is_18_plus"], 0)
        self.assertEqual(record["url"], DETAIL_URL)

    def test_a_payload_that_is_not_a_detail_answer_is_refused(self):
        self.assertEqual(mb.parse_detail_api({"code": 0, "data": {}}, DETAIL_URL), [])
        self.assertEqual(mb.parse_detail_api({"code": 401, "message": "auth"},
                                             DETAIL_URL), [])
        self.assertEqual(mb.parse_detail_api(None, DETAIL_URL), [])


class DeclaredTierTests(unittest.TestCase):
    def test_every_declared_tier_is_a_release_sourced_at_the_detail_page(self):
        # Session 107: each tier is sourced at the detail page — the URL
        # the Session 104b unwrapper turns into a signed MP4 — with
        # ?se=<season>&ep=1 for series (the play API answers ep=0 with
        # zero streams, probed live 2026-11-08).
        record = record_for()
        pairs = [(rel["season"], rel["quality"]) for rel in record["releases"]]
        self.assertEqual(len(pairs), 20, "5 captured seasons × 4 captured tiers")
        self.assertEqual(pairs[0], (1, "360p"))
        self.assertEqual(pairs[-1], (5, "1080p"))
        for rel in record["releases"]:
            self.assertEqual(len(rel["sources"]), 1, rel)
            self.assertEqual(rel["sources"][0]["source_url"],
                             f"{DETAIL_URL}?se={rel['season']}&ep=1", rel)
        self.assertTrue(all(rel["raw_meta"]["declared"] for rel in record["releases"]))

    def test_per_season_episode_counts_are_kept_on_the_post(self):
        renditions = record_for()["raw_meta"]["declared_renditions"]
        self.assertEqual(len(renditions), 20)
        season_two_720 = [r for r in renditions
                          if r["season"] == 2 and r["resolution"] == 720]
        self.assertEqual(season_two_720[0]["episodes"], 20,
                         "measured: S2 720p declares 20 episodes, not 22")
        self.assertEqual(season_two_720[0]["source_host"], "ailok.pe")

    def test_seasons_are_stamped_after_the_renditions_land(self):
        record = record_for()
        self.assertEqual(json.loads(record["seasons"]), [1, 2, 3, 4, 5])
        self.assertEqual(sorted({rel["season"] for rel in record["releases"]}),
                         [1, 2, 3, 4, 5])


class ArtworkTests(unittest.TestCase):
    def test_a_stills_object_becomes_the_backdrop(self):
        record = record_for()
        self.assertEqual(record["backdrop_url"], STILL_URL,
                         "stills is one image object and the only wide image")
        self.assertIn(STILL_URL, json.loads(record["backdrop_urls"]))
        self.assertEqual(record["poster_url"], COVER_URL)


class CreditTests(unittest.TestCase):
    def test_cast_excludes_crew_and_is_deduplicated_by_staff_id(self):
        record = record_for()
        cast = [n.strip() for n in record["cast_names"].split(",")]
        self.assertEqual(cast, ["Dominic Purcell", "Wentworth Miller",
                                "Sarah Wayne Callies", "Robert Knepper"])
        self.assertNotIn("Bobby Roth", record["cast_names"])

    def test_directors_from_the_character_field(self):
        record = record_for()
        self.assertEqual(record["director"],
                         "Bobby Roth, Kevin Hooks, Dwight H. Little")

    def test_writers_are_kept_as_evidence(self):
        record = record_for()
        self.assertEqual(record["raw_meta"]["writers"],
                         "Paul T. Scheuring, Nick Santora")


class LanguageTests(unittest.TestCase):
    def test_audio_and_subtitles_are_split_by_dub_type(self):
        record = record_for()
        self.assertEqual(record["languages"],
                         "Original Audio, French dub, Russian dub")
        subs = record["raw_meta"]["subtitles"]
        self.assertIn("Arabic sub", subs)
        self.assertIn("Indonesian sub", subs)
        self.assertIn("English", subs, "subject.subtitles blob also lands")
        self.assertNotIn("sub", record["languages"].lower())


class KeywordTests(unittest.TestCase):
    def test_populated_keywords_land_in_raw_meta(self):
        payload = {"code": 0, "data": dict(
            DATA, metadata=dict(METADATA, keyWords="prison, escape, brothers"))}
        record = record_for(payload)
        self.assertEqual(record["raw_meta"]["keywords"], "prison, escape, brothers")

    def test_empty_keywords_are_not_invented(self):
        self.assertNotIn("keywords", record_for()["raw_meta"])


class TrailerTests(unittest.TestCase):
    def test_the_trailer_is_evidence_and_never_a_source(self):
        record = record_for()
        self.assertEqual(record["raw_meta"]["trailer_url"], TRAILER_URL)
        urls = [src["source_url"] for rel in record["releases"]
                for src in rel["sources"]]
        self.assertNotIn(TRAILER_URL, urls)
        # Session 107: the 20 sources are the tiers' detail-URL sources,
        # never the trailer.
        self.assertEqual(len(urls), 20)
        self.assertTrue(all(u.startswith(DETAIL_URL) for u in urls), urls)


class StagingTests(unittest.TestCase):
    def test_export_writes_the_rows_with_detail_url_sources(self):
        # Session 107: one detail-URL source per declared tier.
        record = record_for()
        conn = sqlite3.connect(":memory:")
        try:
            totals = mb.export_staging(conn=conn, posts=[record])
            self.assertEqual(totals["posts_written"], 1)
            self.assertEqual(totals["releases_written"], 20)
            self.assertEqual(totals["sources_written"], 20)

            row = conn.execute(
                "SELECT backdrop_url, director, cast_names, seasons, languages"
                " FROM posts").fetchone()
            self.assertEqual(row[0], STILL_URL)
            self.assertEqual(row[1], "Bobby Roth, Kevin Hooks, Dwight H. Little")
            self.assertIn("Dominic Purcell", row[2])
            self.assertEqual(json.loads(row[3]), [1, 2, 3, 4, 5])
            self.assertEqual(row[4], "Original Audio, French dub, Russian dub")

            rel = conn.execute(
                "SELECT season_number, episode_number, quality, audio_languages"
                " FROM releases ORDER BY id LIMIT 1").fetchone()
            self.assertEqual(rel[0], 1)
            self.assertIsNone(rel[1], "a season tier declares no single episode")
            self.assertEqual(rel[2], "360p")

            meta = json.loads(conn.execute(
                "SELECT raw_meta FROM releases ORDER BY id LIMIT 1").fetchone()[0])
            self.assertEqual(meta["episodes"], 22)
        finally:
            conn.close()


class HtmlPathTests(unittest.TestCase):
    def test_the_page_payload_gets_the_same_evidence(self):
        # The Nuxt page hydrates the detail answer under a data key; the credits
        # and keywords sit beside `subject`, where per-anchor lookups cannot see
        # them. This pins the shared fix on the HTML path too.
        page = {"data": {"subject": SUBJECT, "stars": STARS,
                         "metadata": METADATA, "resource": CAPTURED_RESOURCE}}
        records = mb.parse_page(nuxt_script(devalue(page)), DETAIL_URL)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["backdrop_url"], STILL_URL)
        self.assertEqual(record["director"],
                         "Bobby Roth, Kevin Hooks, Dwight H. Little")
        self.assertIn("Dominic Purcell", record["cast_names"])
        self.assertEqual(json.loads(record["seasons"]), [1, 2, 3, 4, 5])
        self.assertEqual(record["languages"],
                         "Original Audio, French dub, Russian dub")


class DownloadApiTests(unittest.TestCase):
    """Captions live in the download API, not the play API (2026-12-09)."""

    def _fake_fetch(self, payload=None, status=200):
        calls = []

        def fetch(url, referer=None):
            calls.append((url, referer))
            return status, url, json.dumps(payload or DOWNLOAD_PAYLOAD)

        return fetch, calls

    def test_download_api_url_shape(self):
        self.assertEqual(
            mb.download_api_url("2835060171381039112",
                                "prison-break-mdR9oayBqn3", 1, 1),
            "https://h5-api.aoneroom.com/wefeed-h5api-bff/subject/download"
            "?subjectId=2835060171381039112&se=1&ep=1"
            "&detailPath=prison-break-mdR9oayBqn3")

    def test_fetch_download_reads_captions_and_vip_map(self):
        fetch, _calls = self._fake_fetch()
        captions, vip = mb.fetch_download(
            "2835060171381039112", "prison-break-mdR9oayBqn3", 1, 1,
            referer="https://themoviebox.example/movies/x?id=1&type=/movie/detail&detailSe=&detailEp=&lang=en",
            fetch=fetch)
        self.assertEqual([c["lan"] for c in captions], ["en", "es"])
        self.assertEqual(vip, {"1080p": True, "720p": False})

    def test_fetch_download_failure_is_empty_not_fatal(self):
        fetch, _calls = self._fake_fetch(status=500)
        self.assertEqual(mb.fetch_download("1", "x", fetch=fetch), ([], {}))

        def boom(url, referer=None):
            raise ConnectionError("down")

        self.assertEqual(mb.fetch_download("1", "x", fetch=boom), ([], {}))

    def test_attach_adds_subtitle_sources_per_season_and_dedupes(self):
        record = record_for()
        fetch, calls = self._fake_fetch()
        added = mb._attach_download_captions(record, fetch=fetch)
        # 2 captions × 4 tiers × 5 seasons.
        self.assertEqual(added, 40)
        self.assertEqual(len(calls), 5)
        self.assertTrue(all("subject/download" in url for url, _ in calls))
        self.assertTrue(all(ref and "/movies/prison-break-mdR9oayBqn3?id="
                            in ref for _url, ref in calls))
        for rel in record["releases"]:
            subs = [s for s in rel["sources"] if s["playback_type"] == "subtitle"]
            self.assertEqual(len(subs), 2, rel)
            self.assertEqual(subs[0]["source_name"], "English")
            self.assertEqual(subs[0]["is_temporary"], 1)
        self.assertEqual(record["raw_meta"]["download_vip_locked"],
                         {"1080p": True, "720p": False})
        # A second attach adds nothing (deduped on source_url).
        self.assertEqual(mb._attach_download_captions(record, fetch=fetch), 0)

    def test_attach_without_subject_id_adds_nothing(self):
        record = record_for()
        record["raw_meta"] = {}
        fetch, calls = self._fake_fetch()
        self.assertEqual(mb._attach_download_captions(record, fetch=fetch), 0)
        self.assertEqual(calls, [])


class CrawlSurfaceTests(unittest.TestCase):
    """The queue decides the surface: a stored subjectId reads the JSON endpoint."""

    def _seed(self, db, raw_json):
        conn = sqlite3.connect(db)
        try:
            mb.ensure_schema(conn)
            conn.execute(
                "INSERT INTO sitemap_cache (loc, lastmod, slug, scraped,"
                " raw_json, error_count) VALUES (?, ?, ?, 0, ?, 0)",
                (DETAIL_URL, None, "prison-break-mdR9oayBqn3", raw_json))
            conn.commit()
        finally:
            conn.close()

    def _crawl(self, db, body, status=200):
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            # The download API answers its own payload (captions + prints);
            # the detail payload would parse as an empty download answer.
            if "subject/download" in url:
                return status, url, json.dumps(DOWNLOAD_PAYLOAD)
            return status, url, body

        with mock.patch.object(mb, "http_get", fake_get), \
                mock.patch.object(mb, "memory_ok", return_value=(True, "ok")):
            totals = mb.crawl_pending(db_path=db, workers=1, delay=0)
        return totals, calls

    def test_a_queued_subject_id_reads_the_json_detail_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "vault.db"
            self._seed(db, json.dumps({"subjectId": SUBJECT["subjectId"]}))
            totals, calls = self._crawl(db, json.dumps(PAYLOAD))
            # Detail first, then one download call per season (se=N, ep=1).
            self.assertEqual(calls,
                             [mb.detail_api_url(SUBJECT["subjectId"])] +
                             [mb.download_api_url(SUBJECT["subjectId"],
                                                 SUBJECT["detailPath"], se, 1)
                              for se in (1, 2, 3, 4, 5)])
            self.assertIn("subjectId=", calls[0])
            self.assertEqual(totals["api_pages"], 1)
            self.assertEqual(totals["releases"], 20)
            # 20 detail-URL sources + 2 captions × 4 tiers × 5 seasons.
            self.assertEqual(totals["sources"], 60)
            with closing(sqlite3.connect(db)) as conn:
                row = conn.execute(
                    "SELECT seasons, backdrop_url, director FROM posts").fetchone()
                self.assertEqual(json.loads(row[0]), [1, 2, 3, 4, 5])
                sub_rows = conn.execute(
                    "SELECT COUNT(*) FROM sources WHERE playback_type='subtitle'"
                    ).fetchone()[0]
                self.assertEqual(sub_rows, 40)
                vip = json.loads(conn.execute(
                    "SELECT raw_meta FROM posts").fetchone()[0])
                self.assertEqual(vip["download_vip_locked"],
                                 {"1080p": True, "720p": False})
                self.assertEqual(row[1], STILL_URL)
                self.assertEqual(row[2], "Bobby Roth, Kevin Hooks, Dwight H. Little")
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*) FROM sitemap_cache WHERE scraped = 1"
                ).fetchone()[0], 1)

    def test_a_legacy_row_without_subject_id_reads_its_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "vault.db"
            self._seed(db, "{}")
            page = nuxt_script(devalue({"data": DATA}))
            totals, calls = self._crawl(db, page)
            self.assertEqual(calls, [DETAIL_URL])
            self.assertEqual(totals["api_pages"], 0)
            self.assertEqual(totals["releases"], 20)

    def test_a_non_detail_answer_fails_the_row_instead_of_inventing_a_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "vault.db"
            self._seed(db, json.dumps({"subjectId": SUBJECT["subjectId"]}))
            totals, _calls = self._crawl(
                db, json.dumps({"code": 401, "message": "login required"}))
            self.assertEqual(totals["failed_rows"], 1)
            self.assertEqual(totals["releases"], 0)
            with closing(sqlite3.connect(db)) as conn:
                scraped, errors, raw = conn.execute(
                    "SELECT scraped, error_count, raw_json FROM sitemap_cache"
                ).fetchone()
                self.assertEqual(scraped, 2, "retryable: PENDING_SELECT keeps it")
                self.assertEqual(errors, 1)
                self.assertEqual(json.loads(raw)["subjectId"],
                                 SUBJECT["subjectId"])


#: Feed-item shape (field population, 2026-11-23): the harvest feed carries
#: `staffList` — typed entries, same shape as `stars` — but no `cast`/`stars`
#: at all, and an empty `description`. Modelled on the live SEAL Team feed
#: item (subjectId 5302091346856006688), whose names sat unused in raw_meta
#: while cast_names stayed NULL. One director, one writer, one untyped
#: producer (staffType 9 — must never become cast), and a duplicated actor
#: (same staffId, two character spellings — deduped).
FEED_STAFF_LIST = [
    {"staffId": "8993816003504131888", "staffType": 1,
     "name": "David Boreanaz", "character": "Jason Hayes"},
    {"staffId": "8458292268125015736", "staffType": 1,
     "name": "Neil Brown Jr.", "character": "Ray Perry"},
    {"staffId": "4705052152108044080", "staffType": 1,
     "name": "A.J. Buckley", "character": "Sonny Quinn"},
    {"staffId": "8993816003504131888", "staffType": 1,
     "name": "David Boreanaz", "character": "Jason Hayes (S1)"},
    {"staffId": "9000000000000000009", "staffType": 2,
     "name": "Christopher Chulack", "character": "Director"},
    {"staffId": "9000000000000000010", "staffType": 3,
     "name": "Benjamin Cavell", "character": "Writer"},
    {"staffId": "9000000000000000011", "staffType": 9,
     "name": "Some Producer", "character": "Producer"},
]
FEED_ITEM = dict(SUBJECT, title="SEAL Team S1-S7", description="",
                 releaseDate="2017-09-27", genre="Action,Drama,War",
                 detailPath="seal-team-a1OiEtlDFj6",
                 subjectId="5302091346856006688", staffList=FEED_STAFF_LIST)
FEED_URL = "https://themoviebox.xyz/detail/seal-team-a1OiEtlDFj6"


class StaffListFallbackTests(unittest.TestCase):
    def test_staff_list_maps_to_cast_director_writers_on_the_harvest_path(self):
        record = mb._build_record(FEED_ITEM, [], FEED_URL)
        self.assertIsNotNone(record)
        self.assertEqual(
            record["cast_names"],
            "David Boreanaz, Neil Brown Jr., A.J. Buckley")
        self.assertEqual(record["director"], "Christopher Chulack")
        self.assertEqual(record["raw_meta"]["writers"], "Benjamin Cavell")
        # The untyped producer never becomes cast, director or writer.
        for field in (record["cast_names"], record["director"],
                      record["raw_meta"]["writers"]):
            self.assertNotIn("Some Producer", field)
        # Raw evidence is still kept.
        self.assertIn("David Boreanaz", record["raw_meta"]["staff"])

    def test_explicit_cast_still_wins_over_staff_list(self):
        item = dict(FEED_ITEM, cast="Someone Else")
        record = mb._build_record(item, [], FEED_URL)
        self.assertEqual(record["cast_names"], "Someone Else")
        # ... but the director still comes from the staff list.
        self.assertEqual(record["director"], "Christopher Chulack")

    def test_untyped_and_bare_string_staff_are_never_cast(self):
        cast, directors, writers = mb._credits_from_staff_list(
            [[{"staffId": "1", "name": "No Type Person"},
              {"staffId": "2", "staffType": 9, "name": "Producer Person"}],
             "Just, A, String"])
        self.assertEqual((cast, directors, writers), ([], [], []))

    def test_detail_path_stars_still_win_over_staff_list(self):
        # The detail answer carries both: stars are the authority there.
        payload = {"code": 0, "message": "ok", "data": dict(
            DATA, subject=dict(SUBJECT, staffList=FEED_STAFF_LIST))}
        record = record_for(payload)
        self.assertIn("Dominic Purcell", record["cast_names"])
        self.assertNotIn("David Boreanaz", record["cast_names"])
        self.assertEqual(record["director"],
                         "Bobby Roth, Kevin Hooks, Dwight H. Little")


if __name__ == "__main__":
    unittest.main(verbosity=2)
