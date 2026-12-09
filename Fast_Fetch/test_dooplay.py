#!/usr/bin/env python3
"""
test_dooplay.py — Offline Unit Tests for the Dooplay doo_player_ajax resolver.

Fixtures mirror the live VM probe (2026-12-09): a Dooplay post page lists
three player options (data-post / data-nume / data-type + a title span);
POSTing /wp-admin/admin-ajax.php with action=doo_player_ajax answers 200
JSON {"embed_url": ..., "type": "iframe"} per option. Post ids, embed
codes and embed hosts below are synthetic fixtures in the same shape,
never live values (live embed URLs are per-mint and expire).
"""

import unittest

import dooplay
from dooplay import DooplayClient, ajax_url_for, parse_player_options

POST_URL = "https://example-movie-site.test/movies/sample-2026-hindi/"
AJAX_URL = "https://example-movie-site.test/wp-admin/admin-ajax.php"

POST_HTML = """
<html><head><title>Sample (2026)</title></head><body>
<script>dtAjax={"url":"/wp-admin/admin-ajax.php","linksnonce":"aa00bb11cc","player_api":"https://example-movie-site.test/wp-json/dooplayer/v2/","play_method":"admin_ajax"};</script>
<ul class="ajax_mode">
<li id="player-option-1" class="dooplay_player_option" data-type="movie" data-post="12345" data-nume="1"><i class="fas fa-play-circle"></i><span class="title">Doodstream</span></li>
<li id="player-option-2" class="dooplay_player_option" data-type="movie" data-post="12345" data-nume="2"><span class="title">Streamwish</span></li>
<li id="player-option-3" class="dooplay_player_option" data-type="movie" data-post="12345" data-nume="3"><span class="title">Filemoon</span></li>
</ul>
</body></html>
"""

EMBEDS = {
    ("12345", "1"): {"embed_url": "https://embed-host-a.test/e/aaa111", "type": "iframe"},
    ("12345", "2"): {"embed_url": "https://embed-host-b.test/e/bbb222", "type": "iframe"},
    ("12345", "3"): {"embed_url": "https://embed-host-a.test/e/ccc333", "type": "iframe"},
}


class FakeClient(DooplayClient):
    """Scripted DooplayClient: no network, canned page + ajax answers."""

    def __init__(self, page, answers=None, page_status=200):
        super().__init__(request_interval=0)
        self._page = page
        self._answers = answers if answers is not None else EMBEDS
        self._page_status = page_status
        self.posts = []

    def get_text(self, url, referer=None, timeout=12.0):
        return (self._page_status, url, self._page, {})

    def post_form(self, url, fields, referer=None, timeout=12.0):
        self.posts.append((url, dict(fields)))
        key = (fields.get("post"), fields.get("nume"))
        if key in self._answers:
            return 200, dict(self._answers[key]), {}
        return 400, None, {}


class TestParsePlayerOptions(unittest.TestCase):
    def test_three_options_parsed(self):
        options = parse_player_options(POST_HTML)
        self.assertEqual(
            [(o["post"], o["nume"], o["type"], o["label"]) for o in options],
            [
                ("12345", "1", "movie", "Doodstream"),
                ("12345", "2", "movie", "Streamwish"),
                ("12345", "3", "movie", "Filemoon"),
            ],
        )

    def test_option_without_title_still_listed(self):
        html = (
            '<li class="dooplay_player_option" data-type="tv" '
            'data-post="777" data-nume="1"></li>'
        )
        options = parse_player_options(html)
        self.assertEqual(len(options), 1)
        self.assertEqual(options[0]["post"], "777")
        self.assertIsNone(options[0]["label"])

    def test_non_numeric_post_or_nume_dropped(self):
        html = (
            '<li class="dooplay_player_option" data-type="movie" '
            'data-post="abc" data-nume="1"></li>'
            '<li class="dooplay_player_option" data-type="movie" '
            'data-post="123" data-nume="x"></li>'
            '<li class="dooplay_player_option" data-type="movie" '
            'data-post="123" data-nume="2"></li>'
        )
        options = parse_player_options(html)
        self.assertEqual([(o["post"], o["nume"]) for o in options], [("123", "2")])

    def test_no_options_returns_empty(self):
        self.assertEqual(parse_player_options("<html>No players</html>"), [])


class TestAjaxUrlFor(unittest.TestCase):
    def test_dtajax_url_joined_onto_origin(self):
        self.assertEqual(ajax_url_for(POST_URL, POST_HTML), AJAX_URL)

    def test_missing_dtajax_falls_back_to_default_path(self):
        self.assertEqual(ajax_url_for(POST_URL, "<html></html>"), AJAX_URL)

    def test_no_html_falls_back_to_default_path(self):
        self.assertEqual(ajax_url_for(POST_URL), AJAX_URL)


class TestResolveEmbeds(unittest.TestCase):
    def test_three_embeds_in_order(self):
        result = FakeClient(POST_HTML).resolve_embeds(POST_URL)
        self.assertEqual(result["post_url"], POST_URL)
        self.assertEqual(result["ajax_url"], AJAX_URL)
        self.assertEqual(
            [(e["nume"], e["label"], e["embed_url"]) for e in result["embeds"]],
            [
                ("1", "Doodstream", "https://embed-host-a.test/e/aaa111"),
                ("2", "Streamwish", "https://embed-host-b.test/e/bbb222"),
                ("3", "Filemoon", "https://embed-host-a.test/e/ccc333"),
            ],
        )
        for e in result["embeds"]:
            self.assertEqual(e["embed_type"], "iframe")

    def test_posts_carry_exact_action_and_fields(self):
        client = FakeClient(POST_HTML)
        client.resolve_embeds(POST_URL)
        self.assertEqual(len(client.posts), 3)
        for url, fields in client.posts:
            self.assertEqual(url, AJAX_URL)
            self.assertEqual(fields["action"], "doo_player_ajax")
            self.assertEqual(fields["post"], "12345")
            self.assertEqual(fields["type"], "movie")
        self.assertEqual(
            [f["nume"] for _, f in client.posts], ["1", "2", "3"]
        )

    def test_failed_option_skipped_not_fatal(self):
        answers = dict(EMBEDS)
        del answers[("12345", "2")]
        result = FakeClient(POST_HTML, answers=answers).resolve_embeds(POST_URL)
        self.assertEqual(
            [e["nume"] for e in result["embeds"]], ["1", "3"]
        )

    def test_non_http_embed_url_skipped(self):
        answers = dict(EMBEDS)
        answers[("12345", "1")] = {"embed_url": "javascript:void(0)", "type": "iframe"}
        answers[("12345", "2")] = {"type": "iframe"}
        result = FakeClient(POST_HTML, answers=answers).resolve_embeds(POST_URL)
        self.assertEqual([e["nume"] for e in result["embeds"]], ["3"])

    def test_post_page_non_200_returns_empty(self):
        result = FakeClient(POST_HTML, page_status=404).resolve_embeds(POST_URL)
        self.assertEqual(result["embeds"], [])
        self.assertEqual(result["ajax_url"], "")

    def test_page_without_options_returns_empty(self):
        result = FakeClient("<html>No players</html>").resolve_embeds(POST_URL)
        self.assertEqual(result["embeds"], [])


if __name__ == "__main__":
    unittest.main()
