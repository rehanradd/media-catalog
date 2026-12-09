#!/usr/bin/env python3
"""
vidxone.py — Vidxone download-gateway session + server-list poll.

A katmoviehd ``/go/`` link mints a 15-minute vidxone session
(``/go/`` -> ``vidxone.com/start?token=...`` -> ``/session/<id>``,
"Select Server"). The server list is NOT in the session page HTML — the
page polls ``GET /session/<id>/servers`` after a ~2 s countdown and the
poll returns JSON ``{"ready": true, "html": "<ul class=gw-servers>..."}``
with one POST form per server (KatDrive, SendCM, HubCloud, GDFlix,
1fichier, FuckingFast), each carrying a 40-char CSRF ``_token``.

This module mints the session and polls that list. It STOPS there: the
next hop is submitting a server form from the same browser session
(the CSRF token is cookie-bound — a curl replay of the extracted token
gets HTTP 419 "Page Expired") and then the FindEdition journey, both of
which need a real browser (re-verify §2.2 / Lane D, live 2026-12-09:
fresh session minted, poll 0 ready=false, poll 1 ready=true, 6 servers).

Constraints:
  - 100% Python standard library only (zero external pip/npm packages).
  - Fresh session per call — sessions live 15 minutes; never store or
    reuse a minted session URL, server-list HTML, or select token.
  - The select URLs + tokens are returned for the caller's browser
    session to submit; this module never POSTs them.
"""

from __future__ import annotations

import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

SESSION_ID_RE = re.compile(r"""^[A-Za-z0-9_-]+$""")

# The session page polls this path (also embedded in the page JS as
# ``serversPath = "/session/<id>/servers"``); the id is taken from the
# minted session URL, never guessed.
_SERVERS_PATH_RE = re.compile(r"""serversPath\s*=\s*["'](/session/[A-Za-z0-9_-]+/servers)["']""")
_SESSION_IN_URL_RE = re.compile(r"""/session/([A-Za-z0-9_-]+)""")
_EXPIRES_RE = re.compile(r"""Session expires ([^<\n]+)""")


def parse_server_forms(html: str) -> list[dict]:
    """Parse the ``/servers`` poll HTML into server rows.

    Each row: ``{"name", "select_url", "token"}`` — the POST target and
    the CSRF token the browser session must submit together. A form
    without a token is still returned (token None); the caller decides
    whether it is submittable.
    """
    servers = []
    for form_m in re.finditer(
        r"""<form[^>]*action=["']([^"']+)["'][^>]*>(.*?)</form>""",
        html,
        re.S,
    ):
        action, body = form_m.group(1), form_m.group(2)
        token_m = re.search(
            r"""name=["']_token["']\s+value=["']([^"']+)["']""", body
        )
        if not token_m:
            token_m = re.search(
                r"""value=["']([^"']+)["']\s+name=["']_token["']""", body
            )
        name_m = re.search(r"""<strong>([^<]+)</strong>""", body)
        servers.append(
            {
                "name": name_m.group(1).strip() if name_m else None,
                "select_url": action,
                "token": token_m.group(1) if token_m else None,
            }
        )
    return servers


class VidxoneClient:
    """HTTP client with a cookie jar; one client = one browser session."""

    def __init__(self, request_interval: float = 0.2):
        self.request_interval = request_interval
        self._last_req_time = 0.0
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookie_jar)
        )

    def _rate_limit(self):
        elapsed = time.time() - self._last_req_time
        if elapsed < self.request_interval:
            time.sleep(self.request_interval - elapsed)
        self._last_req_time = time.time()

    def get_text(
        self, url: str, referer: str | None = None, timeout: float = 12.0
    ) -> tuple[int, str, str, dict]:
        """GET returning (status_code, final_url, html_text, headers)."""
        self._rate_limit()
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if referer:
            headers["Referer"] = referer
        req = urllib.request.Request(url, headers=headers)
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return (
                    resp.status,
                    resp.geturl(),
                    resp.read().decode("utf-8", errors="ignore"),
                    dict(resp.headers),
                )
        except urllib.error.HTTPError as e:
            err_content = e.read().decode("utf-8", errors="ignore") if e.fp else ""
            return e.code, e.geturl(), err_content, dict(e.headers)
        except Exception:
            return 0, url, "", {}

    def get_json(
        self, url: str, referer: str | None = None, timeout: float = 12.0
    ) -> tuple[int, dict | None, dict]:
        """GET returning (status_code, parsed JSON or None, headers)."""
        status, _, text, headers = self.get_text(
            url, referer=referer, timeout=timeout
        )
        if status == 200 and text:
            try:
                return status, json.loads(text), headers
            except Exception:
                return status, None, headers
        return status, None, headers

    def mint_session(self, entry_url: str) -> dict:
        """Mint a fresh 15-minute session from a gateway entry URL.

        ``entry_url`` is a katmoviehd ``/go/`` link or a vidxone URL.
        Returns ``{"session_url", "session_id", "expires"}``; the id is
        empty when no session could be minted (the caller treats that
        as "no gateway here", not an error to retry blindly).
        """
        status, final_url, html_text, _ = self.get_text(entry_url, timeout=12.0)
        if status != 200:
            return {"session_url": final_url, "session_id": "", "expires": None}
        session_id = ""
        m = _SESSION_IN_URL_RE.search(final_url)
        if m and SESSION_ID_RE.match(m.group(1)):
            session_id = m.group(1)
        if not session_id:
            m = _SERVERS_PATH_RE.search(html_text)
            if m:
                session_id = m.group(1).split("/")[2]
        expires_m = _EXPIRES_RE.search(html_text)
        session_url = final_url
        if session_id and "/session/" not in final_url:
            base = urllib.parse.urlsplit(final_url)
            session_url = f"{base.scheme}://{base.netloc}/session/{session_id}"
        return {
            "session_url": session_url,
            "session_id": session_id,
            "expires": expires_m.group(1).strip() if expires_m else None,
        }

    def poll_servers(
        self, session_url: str, attempts: int = 4, interval: float = 3.0
    ) -> list[dict]:
        """Poll ``/session/<id>/servers`` until ready; return the server list.

        The gateway needs ~2 s after the session page loads before the
        list is ready, so the first poll usually answers
        ``{"ready": false}`` — that is expected, not a failure. Returns
        [] when the list never becomes ready (session expired, gateway
        changed shape) instead of raising.
        """
        session_id = ""
        m = _SESSION_IN_URL_RE.search(session_url)
        if m:
            session_id = m.group(1)
        if not session_id or not SESSION_ID_RE.match(session_id):
            return []
        base = urllib.parse.urlsplit(session_url)
        servers_url = (
            f"{base.scheme}://{base.netloc}/session/{session_id}/servers"
        )
        for attempt in range(max(1, attempts)):
            if attempt:
                time.sleep(interval)
            status, payload, _ = self._poll_once(servers_url, session_url)
            if status == 200 and payload and payload.get("ready"):
                return parse_server_forms(payload.get("html") or "")
        return []

    def _poll_once(self, servers_url: str, referer: str):
        """One servers poll with the XHR headers the page itself sends."""
        self._rate_limit()
        req = urllib.request.Request(
            servers_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": referer,
            },
        )
        try:
            with self.opener.open(req, timeout=12.0) as resp:
                return resp.status, json.loads(
                    resp.read().decode("utf-8", errors="ignore")
                ), dict(resp.headers)
        except urllib.error.HTTPError as e:
            try:
                payload = json.loads(
                    e.read().decode("utf-8", errors="ignore")
                )
            except Exception:
                payload = None
            return e.code, payload, dict(e.headers)
        except Exception:
            return 0, None, {}

    def list_servers(self, entry_url: str, attempts: int = 4,
                     interval: float = 3.0) -> dict:
        """Mint a session and poll its server list in one call.

        Returns ``{"session_url", "session_id", "expires", "servers"}``.
        ``servers`` is [] when the session could not be minted or the
        list never became ready — the FindEdition journey after a HubCloud
        select is a browser job and is deliberately NOT attempted here.
        """
        session = self.mint_session(entry_url)
        servers = []
        if session["session_id"]:
            servers = self.poll_servers(
                session["session_url"], attempts=attempts, interval=interval
            )
        return {
            "session_url": session["session_url"],
            "session_id": session["session_id"],
            "expires": session["expires"],
            "servers": servers,
        }
