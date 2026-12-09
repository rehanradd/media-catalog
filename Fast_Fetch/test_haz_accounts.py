#!/usr/bin/env python3
"""test_haz_accounts.py — offline tests for the haz-accounts batch lookup.

Robots re-check §2 F3 / §4 Q8. The fixture item is the real response
probed live from the VM 2026-12-09 for post id 12677. No live network:
the HTTP fetch is injected.
"""

import unittest

import haz_accounts as haz


LIVE_ITEM = {
    "id": 12677,
    "title": "The Laid-Off Cheat-Granting Mage Enjoys a Second Lease on Life Season 1 Multi Audio [Hindi-Tamil-Telugu-Eng-Jpn] 480p, 720p & 1080p HD WEB-DL | 10bit HEVC ESub",
    "url": "https://hindianimeszone.com/the-laid-off-cheat-granting-mage-enjoys-a-second-lease-on-life-season-1-multi-audio-hindi/",
    "image": "https://i.ibb.co/27RWBM5k/web-optimized-1791905277-webp.webp",
}


class BatchLookupUrlTests(unittest.TestCase):

    def test_single_id(self):
        self.assertEqual(
            haz.batch_lookup_url("https://hindianimeszone.com", [12677]),
            "https://hindianimeszone.com/wp-json/haz-accounts/v1/posts?ids=12677")

    def test_default_base_and_multiple_ids(self):
        self.assertEqual(
            haz.batch_lookup_url(None, [12677, 12676]),
            "https://hindianimeszone.com/wp-json/haz-accounts/v1/posts?ids=12677%2C12676")

    def test_24_ids_ok_25_raise(self):
        self.assertIn("ids=", haz.batch_lookup_url(None, list(range(1, 25))))
        with self.assertRaises(ValueError):
            haz.batch_lookup_url(None, list(range(1, 26)))

    def test_empty_and_bad_ids_raise(self):
        for bad in ([], None, [0], [-3], ["12677"], [True], [12.5]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                haz.batch_lookup_url(None, bad)


class ParseBatchResponseTests(unittest.TestCase):

    def test_live_shape_item(self):
        items, error = haz.parse_batch_response({"items": [dict(LIVE_ITEM)]})
        self.assertIsNone(error)
        self.assertEqual(items, [LIVE_ITEM])

    def test_two_ids_one_valid_item(self):
        # Live behaviour: a 2-ID call returned the 1 valid item.
        items, error = haz.parse_batch_response(
            {"items": [dict(LIVE_ITEM), {"id": 99999999}]})
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], 12677)

    def test_error_body(self):
        items, error = haz.parse_batch_response(
            {"code": "haz_ids", "message": "Provide up to 24 post IDs.",
             "data": {"status": 400}})
        self.assertEqual((items, error), ([], "haz_ids"))

    def test_missing_items_and_bad_shapes(self):
        self.assertEqual(haz.parse_batch_response({}), ([], None))
        self.assertEqual(haz.parse_batch_response(None), ([], "bad_response"))
        self.assertEqual(haz.parse_batch_response({"items": "nope"}), ([], None))

    def test_image_missing_becomes_none(self):
        item = {k: v for k, v in LIVE_ITEM.items() if k != "image"}
        items, _ = haz.parse_batch_response({"items": [item]})
        self.assertEqual(items[0]["image"], None)


class IdsFromWpjsonPostsTests(unittest.TestCase):

    def test_extracts_ids_skips_bad_rows(self):
        posts = [{"id": 12677, "slug": "a"}, {"id": "x"}, {"slug": "no-id"},
                 {"id": 0}, {"id": True}, None, {"id": 12676}]
        self.assertEqual(haz.ids_from_wpjson_posts(posts), [12677, 12676])
        self.assertEqual(haz.ids_from_wpjson_posts([]), [])
        self.assertEqual(haz.ids_from_wpjson_posts(None), [])


class LookupPostsTests(unittest.TestCase):

    def test_single_id_live_shape(self):
        requested = []

        def fetch(url):
            requested.append(url)
            return 200, {"items": [dict(LIVE_ITEM)]}

        items = haz.lookup_posts([12677], fetch)
        self.assertEqual(items, [LIVE_ITEM])
        self.assertEqual(requested, [
            "https://hindianimeszone.com/wp-json/haz-accounts/v1/posts?ids=12677"])

    def test_25_ids_chunked_24_plus_1(self):
        requested = []

        def fetch(url):
            requested.append(url)
            return 200, {"items": []}

        self.assertEqual(haz.lookup_posts(list(range(1, 26)), fetch), [])
        self.assertEqual(len(requested), 2)
        self.assertIn("ids=1%2C2", requested[0])
        self.assertTrue(requested[1].endswith("ids=25"))

    def test_non_200_chunk_contributes_nothing(self):
        calls = []

        def fetch(url):
            calls.append(url)
            if "12677" in url:
                return 200, {"items": [dict(LIVE_ITEM)]}
            return 403, {"code": "haz_login", "message": "nope"}

        # 12677 in chunk 1 (24 ids), the bad chunk is the 25th id.
        ids = [12677] + list(range(20000, 20024))
        items = haz.lookup_posts(ids, fetch)
        self.assertEqual(items, [LIVE_ITEM])
        self.assertEqual(len(calls), 2)

    def test_fetch_exception_skips_chunk(self):
        def fetch(url):
            raise RuntimeError("boom")

        self.assertEqual(haz.lookup_posts([12677], fetch), [])

    def test_dedupes_across_chunks(self):
        def fetch(url):
            return 200, {"items": [dict(LIVE_ITEM)]}

        items = haz.lookup_posts([12677] * 30, fetch)
        self.assertEqual(items, [LIVE_ITEM])

    def test_empty_ids_raise(self):
        with self.assertRaises(ValueError):
            haz.lookup_posts([], lambda url: (200, {"items": []}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
