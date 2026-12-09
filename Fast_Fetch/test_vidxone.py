#!/usr/bin/env python3
"""
test_vidxone.py — Offline Unit Tests for the Vidxone server-list poll.

Fixtures mirror the live VM probe (2026-12-09): a katmoviehd /go/ link
302s to a vidxone session page ("Select Server", 15-min life); the page
polls GET /session/<id>/servers, which answers {"ready": false} on the
first poll and {"ready": true, "html": ...} with 6 server forms on the
next. Session ids / CSRF tokens below are synthetic fixtures in the same
shape, never live values (live sessions expire in 15 minutes).
"""

import unittest

import vidxone
from vidxone import VidxoneClient, parse_server_forms

SESSION_ID = "AbC123xYz-_9QwErTyUiOpAsDfGhJkL"
TOKEN = "j0WCTHtGK7Q6baLGWL0QtBPBOUQIU4WYvFm7THxJ"

SESSION_HTML = f"""
<html><head><title>Select Server</title></head><body>
<p>Session expires Dec 9, 12:35 AM UTC</p>
<script>serversPath = "/session/{SESSION_ID}/servers";</script>
<div>Preparing download servers</div>
</body></html>
"""

# One form per server, same shape as the live poll HTML (action +
# hidden _token + <strong> name); token values are synthetic.
SERVERS_HTML = "".join(
    f"""
<li><form class="gw-server-form" method="POST"
      action="https://vidxone.com/session/{SESSION_ID}/select/{name}Token{idx:02d}AbCdEfGhIjKlMnOpQrStUvWxYz0123456789">
    <input type="hidden" name="_token" value="{TOKEN}" autocomplete="off">
    <button type="submit"><span><strong>{name}</strong></span></button>
</form></li>"""
    for idx, name in enumerate(
        ["KatDrive", "SendCM", "HubCloud", "GDFlix", "1fichier", "FuckingFast"]
    )
)


class FakeClient(VidxoneClient):
    """Scripted VidxoneClient: no network, canned pages per URL."""

    def __init__(self, pages, polls):
        super().__init__(request_interval=0)
        self._pages = pages
        self._polls = list(polls)
        self.polled_urls = []
        self.requested = []

    def get_text(self, url, referer=None, timeout=12.0):
        self.requested.append(url)
        return self._pages[url]

    def _poll_once(self, servers_url, referer):
        self.polled_urls.append(servers_url)
        status, payload = self._polls.pop(0)
        return status, payload, {}


def _go_pages():
    return {
        "https://katmoviehd.mom/go/kmhd-279196-480p-links-647mb/": (
            200,
            f"https://vidxone.com/session/{SESSION_ID}",
            SESSION_HTML,
            {},
        ),
    }


class TestParseServerForms(unittest.TestCase):
    def test_six_servers_parsed(self):
        servers = parse_server_forms(SERVERS_HTML)
        self.assertEqual(
            [s["name"] for s in servers],
            ["KatDrive", "SendCM", "HubCloud", "GDFlix", "1fichier",
             "FuckingFast"],
        )
        for s in servers:
            self.assertTrue(s["select_url"].startswith(
                f"https://vidxone.com/session/{SESSION_ID}/select/"))
            self.assertEqual(s["token"], TOKEN)

    def test_form_without_token_still_listed(self):
        html = (
            '<form action="https://vidxone.com/session/X/select/Y">'
            "<button><strong>HubCloud</strong></button></form>"
        )
        servers = parse_server_forms(html)
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]["name"], "HubCloud")
        self.assertIsNone(servers[0]["token"])

    def test_no_forms_returns_empty(self):
        self.assertEqual(parse_server_forms("<html>No servers</html>"), [])


class TestMintSession(unittest.TestCase):
    def test_session_id_from_redirect_url(self):
        client = FakeClient(_go_pages(), [])
        session = client.mint_session(
            "https://katmoviehd.mom/go/kmhd-279196-480p-links-647mb/"
        )
        self.assertEqual(session["session_id"], SESSION_ID)
        self.assertEqual(
            session["session_url"],
            f"https://vidxone.com/session/{SESSION_ID}",
        )
        self.assertEqual(session["expires"], "Dec 9, 12:35 AM UTC")

    def test_session_id_from_servers_path_when_url_has_none(self):
        pages = {
            "https://vidxone.com/start?token=abc": (
                200,
                "https://vidxone.com/start?token=abc",
                SESSION_HTML,
                {},
            ),
        }
        client = FakeClient(pages, [])
        session = client.mint_session("https://vidxone.com/start?token=abc")
        self.assertEqual(session["session_id"], SESSION_ID)
        self.assertEqual(
            session["session_url"],
            f"https://vidxone.com/session/{SESSION_ID}",
        )

    def test_non_200_mints_nothing(self):
        pages = {
            "https://katmoviehd.mom/go/dead/": (404, "https://katmoviehd.mom/go/dead/", "", {}),
        }
        client = FakeClient(pages, [])
        session = client.mint_session("https://katmoviehd.mom/go/dead/")
        self.assertEqual(session["session_id"], "")


class TestPollServers(unittest.TestCase):
    def test_first_poll_not_ready_then_ready(self):
        polls = [
            (200, {"ready": False, "html": ""}),
            (200, {"ready": True, "html": SERVERS_HTML}),
        ]
        client = FakeClient(_go_pages(), polls)
        servers = client.poll_servers(
            f"https://vidxone.com/session/{SESSION_ID}", interval=0
        )
        self.assertEqual(len(servers), 6)
        self.assertEqual(servers[2]["name"], "HubCloud")
        self.assertEqual(len(client.polled_urls), 2)
        self.assertTrue(
            client.polled_urls[0].endswith(f"/session/{SESSION_ID}/servers")
        )

    def test_never_ready_returns_empty(self):
        polls = [(200, {"ready": False, "html": ""})] * 4
        client = FakeClient(_go_pages(), polls)
        self.assertEqual(
            client.poll_servers(
                f"https://vidxone.com/session/{SESSION_ID}",
                attempts=4,
                interval=0,
            ),
            [],
        )

    def test_malformed_poll_returns_empty(self):
        polls = [(200, None)] * 2
        client = FakeClient(_go_pages(), polls)
        self.assertEqual(
            client.poll_servers(
                f"https://vidxone.com/session/{SESSION_ID}",
                attempts=2,
                interval=0,
            ),
            [],
        )

    def test_bad_session_url_returns_empty_without_polling(self):
        client = FakeClient(_go_pages(), [])
        self.assertEqual(client.poll_servers("https://vidxone.com/"), [])
        self.assertEqual(client.polled_urls, [])


class TestListServers(unittest.TestCase):
    def test_end_to_end_mocked(self):
        polls = [
            (200, {"ready": False, "html": ""}),
            (200, {"ready": True, "html": SERVERS_HTML}),
        ]
        client = FakeClient(_go_pages(), polls)
        result = client.list_servers(
            "https://katmoviehd.mom/go/kmhd-279196-480p-links-647mb/",
            interval=0,
        )
        self.assertEqual(result["session_id"], SESSION_ID)
        self.assertEqual(
            [s["name"] for s in result["servers"]],
            ["KatDrive", "SendCM", "HubCloud", "GDFlix", "1fichier",
             "FuckingFast"],
        )

    def test_no_select_post_is_ever_issued(self):
        # The module stops at the list: no POST helper exists at all.
        self.assertFalse(hasattr(VidxoneClient, "select_server"))
        self.assertFalse(hasattr(VidxoneClient, "post_form"))


if __name__ == "__main__":
    unittest.main()
