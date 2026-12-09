#!/usr/bin/env python3
"""
dooplay.py — Dooplay theme player options -> admin-ajax embed URLs.

A Dooplay-theme post page (e.g. moviehax) lists its watch servers as
``<li class="dooplay_player_option" data-type="movie" data-post="<id>"
data-nume="<n>">`` elements. Clicking one POSTs
``/wp-admin/admin-ajax.php`` with ``action=doo_player_ajax`` plus
``post`` / ``nume`` / ``type`` — no nonce is needed (a wrong action name
answers HTTP 400 "0"; the exact call answers 200 JSON
``{"embed_url": "https://<embed-host>/e/<code>", "type": "iframe"}``).

This module fetches the post page, reads its player options, and replays
that exact call once per option. It STOPS at the embed URLs: the embeds
themselves (playmogo, Byse) are Cloudflare / PoW-gated and are browser
jobs, so this module never fetches them and never tries to resolve past
them (re-verify §5 item 6 / Lane B item 35, live 2026-12-09: fresh probe
replayed nume 1/2/3 and got the same three embed URLs Lane B recorded).

Constraints:
  - 100% Python standard library only (zero external pip/npm packages).
  - Fresh mint per call — the post id, nume and type are read from the
    live post page, never stored or reused; no embed URL is ever banked.
  - No hardcoded embed hosts: the embed host comes from the ajax answer,
    never from a list in this module.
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

ACTION = "doo_player_ajax"

# <li id="player-option-1" class="dooplay_player_option" data-type="movie"
#     data-post="99337" data-nume="1"> ... <span class="title">Doodstream</span>
_OPTION_RE = re.compile(
    r"""<li[^>]*class=["'][^"']*dooplay_player_option[^"']*["'][^>]*>""",
    re.S,
)
_ATTR_RE = re.compile(r"""data-(type|post|nume)=["']([^"']+)["']""")
_TITLE_RE = re.compile(r"""<span[^>]*class=["']title["'][^>]*>([^<]+)</span>""")

# dtAjax={"url":"/wp-admin/admin-ajax.php", ..., "play_method":"admin_ajax", ...}
_DT_AJAX_URL_RE = re.compile(
    r"""dtAjax\s*=\s*\{[^}]*?"url"\s*:\s*"([^"]+)\""""
)

_DIGITS_RE = re.compile(r"""^\d+$""")
_HTTP_URL_RE = re.compile(r"""^https?://[^/\s]+/\S+$""")


def parse_player_options(html: str) -> list[dict]:
    """Parse the post page's player-option <li> elements.

    Each row: ``{"post", "nume", "type", "label"}``. A row whose post id
    or nume is not plain digits is dropped (the ajax call takes numeric
    ids only); a row without a title span still counts with label None.
    """
    options = []
    for li_m in _OPTION_RE.finditer(html):
        tag = li_m.group(0)
        attrs = dict(_ATTR_RE.findall(tag))
        post = attrs.get("post", "")
        nume = attrs.get("nume", "")
        if not _DIGITS_RE.match(post) or not _DIGITS_RE.match(nume):
            continue
        # The label lives inside the <li> body, after the opening tag.
        body_end = html.find("</li>", li_m.end())
        body = html[li_m.end():body_end if body_end != -1 else li_m.end() + 400]
        title_m = _TITLE_RE.search(body)
        options.append(
            {
                "post": post,
                "nume": nume,
                "type": attrs.get("type", ""),
                "label": title_m.group(1).strip() if title_m else None,
            }
        )
    return options


def ajax_url_for(post_url: str, html: str = "") -> str:
    """The admin-ajax URL for a post page.

    Read from the page's ``dtAjax.url`` when present (relative
    ``/wp-admin/admin-ajax.php`` joined onto the post origin); otherwise
    the same path on the post origin. Never a hardcoded site host.
    """
    base = urllib.parse.urlsplit(post_url)
    origin = f"{base.scheme}://{base.netloc}"
    if html:
        m = _DT_AJAX_URL_RE.search(html)
        if m:
            return urllib.parse.urljoin(origin + "/", m.group(1).lstrip("/"))
    return origin + "/wp-admin/admin-ajax.php"


class DooplayClient:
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

    def post_form(
        self, url: str, fields: dict, referer: str | None = None,
        timeout: float = 12.0,
    ) -> tuple[int, dict | None, dict]:
        """Form POST returning (status_code, parsed JSON or None, headers).

        A non-200 answer or a non-JSON body yields None (the ajax
        endpoint answers HTTP 400 "0" for a wrong action name — that is a
        wrong call, not a JSON payload to parse).
        """
        self._rate_limit()
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Requested-With": "XMLHttpRequest",
        }
        if referer:
            headers["Referer"] = referer
        data = urllib.parse.urlencode(fields).encode()
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", errors="ignore")
                try:
                    return resp.status, json.loads(text), dict(resp.headers)
                except Exception:
                    return resp.status, None, dict(resp.headers)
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

    def resolve_embeds(self, post_url: str) -> dict:
        """Resolve a Dooplay post page to its player embed URLs.

        Returns ``{"post_url", "ajax_url", "embeds"}`` where each embed
        is ``{"post", "nume", "type", "label", "embed_url", "embed_type"}``.
        An option whose ajax call fails, answers non-JSON, or carries no
        http(s) ``embed_url`` is skipped, not fatal — the other servers
        still resolve. The returned embed URLs are the STOPPING point:
        the embeds behind them are browser-gated and are never fetched
        here.
        """
        status, _, html_text, _ = self.get_text(post_url, timeout=12.0)
        if status != 200 or not html_text:
            return {"post_url": post_url, "ajax_url": "", "embeds": []}
        ajax_url = ajax_url_for(post_url, html_text)
        embeds = []
        for option in parse_player_options(html_text):
            status, payload, _ = self.post_form(
                ajax_url,
                {
                    "action": ACTION,
                    "post": option["post"],
                    "nume": option["nume"],
                    "type": option["type"],
                },
                referer=post_url,
            )
            if status != 200 or not isinstance(payload, dict):
                continue
            embed_url = payload.get("embed_url") or ""
            if not isinstance(embed_url, str) or not _HTTP_URL_RE.match(embed_url):
                continue
            embeds.append(
                {
                    "post": option["post"],
                    "nume": option["nume"],
                    "type": option["type"],
                    "label": option["label"],
                    "embed_url": embed_url,
                    "embed_type": payload.get("type"),
                }
            )
        return {"post_url": post_url, "ajax_url": ajax_url, "embeds": embeds}
