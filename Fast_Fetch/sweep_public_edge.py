#!/usr/bin/env python3
"""Real-data leak sweep — the operator's gate before an API change ships.

`test_redact.py` proves the projection on a planted fixture. This proves it on
the *catalog*: it boots the server against a real database (a snapshot copy, so
the live ledger is never touched), walks a sample of every site in it, and tries
to make the public port say a site name, a hoster name, or an upstream URL.

    python3 -S Fast_Fetch/sweep_public_edge.py --db /path/to/catalog_snapshot.db
    python3 -S Fast_Fetch/sweep_public_edge.py --db … --probe   # resolve some handles

Exit code 0 means: on every sampled post and every public route, no brand-shaped
needle appeared, no foreign URL host appeared, no provenance key appeared, the
operator-only routes were 404, a raw row id was 400, and hidden titles answered
exactly as absent ones. It also means the *operator* port still answers with all
of that — without that positive control, a silent projection could pass this
test while the healing pipeline quietly lost its data. Two deliberate
publications are removed before the scan: per-URL ``http_headers`` values and
hybrid-recipe entries (``_without_http_headers``,
``_without_recipe_entries``) — a recipe entry URL naming its host is mint
data, not a leak.

Stdlib only, loopback only, and deliberately small: this box is one core, so the
JIT resolver (which is network-bound) is probed for a handful of links, not
thousands.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "Fast_Fetch"))

#: Hosts a public body is allowed to name: our own server, and the public art
#: CDNs whose URLs we hand out verbatim. Anything else was written by an upstream.
OUR_HOSTS = {"localhost", "127.0.0.1", "www.w3.org", "img.youtube.com",
             "i.ytimg.com", "fonts.googleapis.com", "fonts.gstatic.com"}


def _without_http_headers(body: str) -> str:
    """A route body with every ``http_headers`` value removed.

    App fix #1 (server half) deliberately publishes per-URL request
    headers (``Referer`` / ``Origin``) whose VALUES name an upstream
    page — the player cannot request a header-gated file without them,
    and no client is sent to that page. The sweep's job is to catch
    every OTHER upstream host, so the scan runs on the body with
    exactly this one deliberate publication removed: a ``Referer``
    naming ``embed.vidrift.net`` passes, while the same host named
    anywhere else in the body still flags. A body that is not JSON
    (an export file) is returned unchanged — exports carry no bundle
    headers. Never raises: an unserialisable body scans as-is.
    """
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return body

    def _strip(obj):
        if isinstance(obj, dict):
            return {key: ({} if key == "http_headers" else _strip(value))
                    for key, value in obj.items()}
        if isinstance(obj, list):
            return [_strip(value) for value in obj]
        return obj

    try:
        return json.dumps(_strip(data))
    except (TypeError, ValueError):
        return body


def _is_http_url(value) -> bool:
    return isinstance(value, str) and (
        value.startswith("http://") or value.startswith("https://"))


def _without_recipe_entries(body: str) -> str:
    """A route body with every recipe's deliberate publications removed.

    A hybrid recipe intentionally names its host — the ``host`` label and
    the entry URLs in its steps — because the app must fetch those hosts
    from the user's IP to mint the file at play time (recipe_engine module
    docstring, "Privacy boundary"). That is functional mint data, not
    provenance leakage, but the scan below would flag it three ways at
    once: the ``host`` label is a brand needle (``pixeldrain``), every
    step ``url`` names an upstream host, and ``url`` is a PROVENANCE key.
    So the scan runs on the body with exactly those publications removed:
    inside a ``recipes`` list only, each recipe's ``host`` value, each
    step's ``url`` key and ``pattern`` value, and any http(s) URL among
    the recipe's ``headers`` values (the ``Referer`` entry URL the
    transcribers set). The ``url`` key must go, not just its value:
    ``url`` is a PROVENANCE key, and the provenance check flags the
    name wherever it appears. The ``pattern`` is regex source the app
    applies to a fetched page, not a link — but the animetoonhindi
    pattern carries a literal ``https://video-downloads…`` fragment
    the URL scan would otherwise read as a host. Everything else in the recipe stays scanned
    (ids, ranks, bands, step types, extract sources), and a ``url`` key, a
    host name or a brand needle anywhere OUTSIDE ``recipes`` still flags.
    A body that is not JSON is returned unchanged. Never raises: an
    unserialisable body scans as-is.
    """
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return body

    def _strip_recipe(recipe):
        if not isinstance(recipe, dict):
            return recipe
        out = dict(recipe)
        if "host" in out:
            out["host"] = ""
        headers = out.get("headers")
        if isinstance(headers, dict):
            out["headers"] = {
                name: ("" if _is_http_url(value) else value)
                for name, value in headers.items()
            }
        steps = out.get("steps")
        if isinstance(steps, list):
            stripped = []
            for step in steps:
                if not isinstance(step, dict):
                    stripped.append(step)
                    continue
                # ``url`` is a PROVENANCE key: emptying its value is not
                # enough, the key itself must go — the provenance check
                # flags the name wherever it appears. ``pattern`` is
                # regex source, not a key the edge forbids, so emptying
                # its value (which carries the URL fragment) suffices.
                clean = {}
                for key, value in step.items():
                    if key == "url":
                        continue
                    clean[key] = "" if key == "pattern" else value
                stripped.append(clean)
            out["steps"] = stripped
        return out

    def _strip(obj):
        if isinstance(obj, dict):
            if isinstance(obj.get("recipes"), list):
                out = {key: _strip(value) for key, value in obj.items()
                       if key != "recipes"}
                out["recipes"] = [_strip_recipe(r) for r in obj["recipes"]]
                return out
            return {key: _strip(value) for key, value in obj.items()}
        if isinstance(obj, list):
            return [_strip(value) for value in obj]
        return obj

    try:
        return json.dumps(_strip(data))
    except (TypeError, ValueError):
        return body


#: The anchor work for the /play probe — Final Destination 5, the work
#: every live play check already uses.
PLAY_PROBE_ANCHOR = 9917

#: Evidence window the /play probe mirrors:
#: ``recipe_engine.DEFAULT_RECIPE_TTL_SECONDS`` (24 h). A link whose
#: latest ok-probe is older than this cannot carry a recipe, so the
#: sample picker only trusts ok evidence inside it.
PLAY_SAMPLE_TTL_SECONDS = 86400

#: Services ``recipe_engine.transcribe`` can turn into a recipe. Vidmoly
#: is deliberately absent: the live ledger banks vidmoly rows under
#: service ``embed``, so ``transcribe("embed", …)`` returns None and a
#: vidmoly pick would prove nothing until that label is fixed
#: (a separate lane).
PLAY_SAMPLE_SERVICES = ("pixeldrain", "hubcloud", "animetoonhindi")


def _pick_play_sample(conn, now, limit=5):
    """Works for the /play probe: the anchor first, then the works whose
    most recent ok evidence on a transcribable service is freshest.

    Non-adult only — the sweep never plays a flagged work. On any
    sqlite error the anchor alone is the sample: a broken picker must
    not take the probe down with it.
    """
    picked = [PLAY_PROBE_ANCHOR]
    try:
        placeholders = ",".join("?" for _ in PLAY_SAMPLE_SERVICES)
        rows = conn.execute(
            f"""SELECT w.id, MAX(e.probed_at) AS proven_at
                FROM cat_works w
                JOIN cat_links l ON l.work_id = w.id
                JOIN cat_link_evidence e ON e.link_id = l.id AND e.ok = 1
                WHERE l.service IN ({placeholders})
                  AND e.probed_at >= ?
                  AND (w.is_18_plus IS NULL OR w.is_18_plus = 0)
                  AND w.id != ?
                GROUP BY w.id
                ORDER BY proven_at DESC
                LIMIT ?""",
            (*PLAY_SAMPLE_SERVICES, now - PLAY_SAMPLE_TTL_SECONDS,
             PLAY_PROBE_ANCHOR, limit - 1)).fetchall()
        picked.extend(int(row[0]) for row in rows)
    except sqlite3.Error:
        pass
    return picked


class Sweep:
    def __init__(self, public: int, operator: int):
        self.public = public
        self.operator = operator
        #: Every route on the operator port now requires a credential, so a sweep that
        #: means to read it as the operator has to present the token the server was
        #: started with. Reuse the operator's own if it is configured, else mint one
        #: for this run — it is generated, never logged, and dies with the process.
        self.admin_token = os.environ.get("RADD_ADMIN_TOKEN") or os.urandom(18).hex()
        self.failures: list[str] = []
        self.notes: list[str] = []
        self.soft: list[str] = []
        self.seen_soft: set[tuple[str, str]] = set()
        self.reported: set[tuple[str, str]] = set()
        self.url_hosts: set[str] = set()
        self.brand_re = re.compile(r"(?!x)x")
        self.plain_re = re.compile(r"(?!x)x")

    # ── reporting ────────────────────────────────────────────────────────────
    def flag(self, text: str) -> None:
        if text not in self.failures:
            self.failures.append(text)

    def report(self, route: str, needle: str, body: str) -> None:
        key = (route, needle.lower())
        if key in self.reported:
            return
        self.reported.add(key)
        pos = body.lower().find(needle.lower())
        window = body[max(0, pos - 90):pos + 90].replace("\n", " ")
        self.failures.append(f"{route}: {needle!r} -> …{window}…")

    def note_plain_word(self, route: str, needle: str, body: str) -> None:
        """A bare English word that some hoster happens to use as its label
        ("drop", "click", "embed") is not a leak on its own — `redact` deliberately
        does not delete those from display text, because an honest label would go
        with them. Collected here for a human to read, never asserted."""
        key = (route, needle.lower())
        if key in self.seen_soft:
            return
        self.seen_soft.add(key)
        pos = body.lower().find(needle.lower())
        self.soft.append(f"{route}: {needle!r} -> "
                         f"…{body[max(0, pos - 70):pos + 70].replace(chr(10), ' ')}…")

    # ── transport ────────────────────────────────────────────────────────────
    @staticmethod
    def _get(port: int, path: str, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
        try:
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}",
                                               **(headers or {})})
            response = conn.getresponse()
            return (response.status, dict(response.getheaders()),
                    response.read().decode("utf-8", "replace"))
        except (OSError, http.client.HTTPException) as ex:
            return 0, {}, f"{type(ex).__name__}: {ex}"
        finally:
            conn.close()

    def get(self, port: int, path: str):
        """This sweep is the traffic that trips our own limiter, so a 429 here
        means the route was never looked at — wait it out instead of passing it."""
        sent = ({"Authorization": "Bearer " + self.admin_token}
                if port == self.operator else None)
        status, headers, body = 429, {}, ""
        for attempt in range(4):
            status, headers, body = self._get(port, path, sent)
            if status != 429:
                return status, headers, body
            time.sleep(min(10 * (attempt + 1), 45))
        self.flag(f"still rate-limited after retries: {path}")
        return status, headers, body

    # ── POST transport (the /play edge) ─────────────────────────────────────
    @staticmethod
    def _post(port: int, path: str, payload: dict):
        """One POST, mirroring ``_get``: JSON body, 180 s timeout, and a
        transport error answers (0, {}, "...") instead of raising."""
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
        try:
            conn.request("POST", path, body=json.dumps(payload),
                         headers={"Host": f"127.0.0.1:{port}",
                                  "Content-Type": "application/json"})
            response = conn.getresponse()
            return (response.status, dict(response.getheaders()),
                    response.read().decode("utf-8", "replace"))
        except (OSError, http.client.HTTPException) as ex:
            return 0, {}, f"{type(ex).__name__}: {ex}"
        finally:
            conn.close()

    def post(self, port: int, path: str, payload: dict):
        """POST mirror of ``get``: same 4-attempt 429 retry, same backoff,
        same flag when the limiter never lets go."""
        status, headers, body = 429, {}, ""
        for attempt in range(4):
            status, headers, body = self._post(port, path, payload)
            if status != 429:
                return status, headers, body
            time.sleep(min(10 * (attempt + 1), 45))
        self.flag(f"still rate-limited after retries: {path}")
        return status, headers, body

    # ── the four questions every route gets asked ────────────────────────────
    def assert_clean(self, label: str, body: str) -> None:
        """The leak assertions, independent of transport: a live route body and a
        pre-rendered export file get asked the exact same questions.

        The scan runs on the body with the deliberately-published
        ``http_headers`` values removed (see ``_without_http_headers``)
        and the recipe entries removed (see ``_without_recipe_entries``):
        a Referer value is an upstream host the server means to publish,
        and a recipe entry URL is a host the app must fetch to mint — and
        scanning either would flag the fix itself while hiding any real
        leak beside it."""
        scanned = _without_recipe_entries(_without_http_headers(body))
        for match in self.brand_re.finditer(scanned):
            self.report(label, match.group(0), scanned)
        for match in self.plain_re.finditer(scanned):
            self.note_plain_word(label, match.group(0), scanned)
        for match in re.finditer(r"https?://([A-Za-z0-9._-]+)", scanned):
            host = match.group(1).lower()
            self.url_hosts.add(host)
            if host not in OUR_HOSTS and not host.startswith("127."):
                self.flag(f"{label}: hands out upstream host {host}")
        import redact
        try:
            keys = redact.provenance_keys(json.loads(scanned))
        except (json.JSONDecodeError, ValueError):
            return
        if keys:
            self.flag(f"{label}: publishes keys {sorted(set(keys))}")

    def scan(self, path: str, port: int | None = None, expect=(200, 302),
             label="public"):
        port = self.public if port is None else port
        status, _headers, body = self.get(port, path)
        if status not in expect:
            self.flag(f"{label} {path}: status {status}")
            return status, {}, body
        if label == "operator":
            return status, {}, body
        self.assert_clean(f"{label} {path}", body)
        return status, {}, body

    def must_be_404(self, path: str, port: int | None = None, why: str = "route"):
        status, _, _ = self.get(self.public if port is None else port, path)
        if status != 404:
            self.flag(f"public answered {why} {path} with {status}")

    def probe_play(self, work_ids) -> None:
        """POST /api/v2/play for each work and scan the bundle.

        The walk never fetched /play, so the recipe-entry exception was
        unproven on live traffic: a bundle's ``recipes`` are the one
        place the server deliberately names upstream hosts in a public
        body, and only a real POST proves the exception holds there
        while a leak beside it still flags. Never raises — a work that
        errors is noted and skipped, and a bundle carrying no recipes
        is a legal answer, not a failure."""
        with_recipes = 0
        for wid in work_ids:
            try:
                status, _headers, body = self.post(
                    self.public, "/api/v2/play", {"work_id": wid})
                if status != 200:
                    self.notes.append(f"play probe work {wid}: status {status}")
                    continue
                try:
                    data = json.loads(body)
                except (json.JSONDecodeError, ValueError):
                    self.notes.append(f"play probe work {wid}: non-JSON 200")
                    continue
                if data.get("recipes"):
                    with_recipes += 1
                self.assert_clean(f"public /api/v2/play work {wid}", body)
            except Exception as ex:  # noqa: BLE001 — per-work, never fatal
                self.notes.append(
                    f"play probe work {wid}: {type(ex).__name__}: {ex}")
        self.notes.append(
            f"play probe: {len(work_ids)} works, {with_recipes} carried recipes")

    def sweep_export(self, conn, db: str, hidden_ids, hidden_titles) -> None:
        """Ask the export the same questions as the live edge — qoder13 night order.

        The static JSON has no runtime gate: whatever lands on disk is public
        forever. So the exporter's staging output gets the identical needle,
        host, provenance-key assertions as a route body, plus two checks a
        route does not need: every result key must be inside the projected
        view, and no flagged work may appear by id — with the twin-title
        subtlety handled the same way by-media handles it (an identical
        unflagged title elsewhere is not a leak of THIS work)."""
        import catalog_exporter
        import redact
        allowed = set(redact.VIEWS["post_brief"]) | {"poster_url", "backdrop_urls"}
        stage = "/tmp/radd-sweep-export-stage"  # staging only; /var/www is not authorized
        manifest = catalog_exporter.export_catalog(
            db, stage, pages=3, per_page=20, verbose=False)
        blob_parts = []
        for f in sorted(Path(stage).rglob("*.json")):
            text = f.read_text(encoding="utf-8")
            blob_parts.append(text)
            self.assert_clean(f"export {f.relative_to(stage)}", text)
            if f.name == "manifest.json":
                continue
            for item in json.loads(text).get("results", []):
                extra = set(item) - allowed
                if extra:
                    self.flag(f"export {f.name}: un-projected columns {sorted(extra)}")
                if item.get("id") in hidden_ids:
                    self.flag(f"export {f.name}: publishes flagged post {item['id']}")
        blob = "\n".join(blob_parts)
        for hid, title in hidden_titles:
            if title and title in blob:
                twins = conn.execute(
                    "SELECT COUNT(*) FROM posts WHERE is_18_plus = 0"
                    " AND (title = ? OR clean_title = ?)", (title, title)).fetchone()[0]
                if twins == 0:
                    self.flag(f"export bytes: flagged work {hid} title {title!r} present")
                else:
                    self.notes.append(
                        f"export contains {title!r} but it is an unflagged same-title "
                        f"work ({twins} rows), not flagged post {hid}")
        self.notes.append(
            f"exported {len(manifest['files'])} staging files to {stage}; "
            f"twin clause suppressed "
            f"{manifest['works_suppressed_by_canonical_key_clause']} works")

    # ── vocabulary ───────────────────────────────────────────────────────────
    def harvest(self, conn, redact, db: str, cache: str | None) -> tuple:
        """Every site name and upstream host the ledger recorded, plus redact's own
        vetted vocabulary. Expensive on a multi-gigabyte catalog, so it is cached."""
        if cache and Path(cache).exists():
            data = json.load(open(cache))
            print(f"[i] needles from cache: {len(data['needles'])}")
            return data["sites"], set(data["hosts"]), set(data["needles"])
        sites = [r[0] for r in conn.execute(
            "SELECT DISTINCT source_site FROM posts WHERE source_site IS NOT NULL")]
        hosts = set()
        for col, table in (("final_url", "download_sources"),
                           ("source_url", "download_sources"),
                           ("url", "posts"), ("intermediate_url", "releases"),
                           ("origin_url", "releases")):
            for (value,) in conn.execute(
                    f"SELECT DISTINCT substr({col}, instr({col}, '//') + 2) "
                    f"FROM {table} WHERE {col} LIKE 'http%'"):
                head = str(value or "").split("/")[0].split(":")[0].lower()
                if "." in head:
                    hosts.add(head)
        needles = set(redact.site_needles(db)) | {h.lower() for h in hosts} \
            | {s.lower() for s in sites}
        if cache:
            try:
                json.dump({"sites": sites, "hosts": sorted(hosts),
                           "needles": sorted(needles)}, open(cache, "w"))
            except OSError:
                pass
        return sites, hosts, needles

    def compile_patterns(self, redact, sites, needles) -> None:
        """Two buckets, and the split is redact's own: a token shaped like a brand
        (a dot, a hyphen, a digit, a domain, or a name in the site list) must never
        appear in a public body, so it is asserted. A plain word is only collected."""
        needles = {n for n in needles
                   if n and len(n) >= 4 and n not in redact.GENERIC_TOKENS}
        named = {s.lower() for s in sites}
        brand = {n for n in needles
                 if re.search(r"[-.0-9]", n) or n in named or redact.brand_shaped(n)}
        plain = sorted(needles - brand, key=len, reverse=True)
        self.brand_re = re.compile(
            r"\b(" + "|".join(re.escape(n) for n in
                              sorted(brand, key=len, reverse=True)) + r")\b",
            re.IGNORECASE) if brand else re.compile(r"(?!x)x")
        self.plain_re = re.compile(
            r"\b(" + "|".join(re.escape(n) for n in plain) + r")\b",
            re.IGNORECASE) if plain else re.compile(r"(?!x)x")
        print(f"[i] needles: {len(needles)} asserted {len(brand)}, "
              f"reviewed-by-hand {len(plain)}, sites {len(sites)}")

    # ── the walk ─────────────────────────────────────────────────────────────
    def run(self, db: str, probe: bool, sample_posts: int, secret: str,
            export: bool = False) -> int:
        os.environ["RADD_DB_PATH"] = db
        import redact
        OUR_HOSTS.update(redact.PUBLIC_IMAGE_HOSTS)
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        # A cache beside a read-only snapshot is a luxury; recomputing is slower
        # but the sweep must run either way.
        try:
            self.harvest_cache = db + ".sweep_needles.json"
        except OSError:
            self.harvest_cache = None
        sites, hosts, needles = self.harvest(conn, redact, db, self.harvest_cache)
        self.compile_patterns(redact, sites, needles)

        ids = [r[0] for r in conn.execute(
            "SELECT id FROM posts WHERE is_18_plus IS NULL OR is_18_plus = 0 "
            "ORDER BY RANDOM() LIMIT ?", (sample_posts,))]
        per_site = [r[0] for r in conn.execute(
            "SELECT MAX(id) FROM posts WHERE source_site IS NOT NULL "
            "AND (is_18_plus IS NULL OR is_18_plus = 0) GROUP BY source_site")]
        hidden_rows = conn.execute(
            "SELECT id, COALESCE(NULLIF(clean_title,''), title) AS t FROM posts"
            " WHERE is_18_plus = 1 ORDER BY RANDOM() LIMIT 10").fetchall()
        hidden = [r[0] for r in hidden_rows]
        hidden_titles = [(int(r[0]), str(r["t"]).strip()) for r in hidden_rows if r["t"]]
        sample_titles = [str(r[0]) for r in conn.execute(
            "SELECT COALESCE(NULLIF(clean_title,''), title) FROM posts"
            " WHERE (is_18_plus IS NULL OR is_18_plus = 0)"
            " AND COALESCE(NULLIF(clean_title,''), title) IS NOT NULL"
            " ORDER BY RANDOM() LIMIT 6") if r[0]]
        sample = sorted(set(ids + per_site))
        play_sample = _pick_play_sample(conn, int(time.time()))
        raw_link_row = conn.execute(
            "SELECT s.id FROM download_sources s JOIN releases r ON r.id = s.release_id "
            "JOIN posts p ON p.id = r.post_id WHERE p.is_18_plus = 0 LIMIT 1").fetchone()
        raw_link = raw_link_row[0] if raw_link_row else 1

        env = dict(os.environ, RADD_DB_PATH=db,
                   RADD_INTERNAL_PORT=str(self.operator), RADD_STREAM_SECRET=secret,
                   RADD_ADMIN_TOKEN=self.admin_token)
        server = subprocess.Popen(
            [sys.executable, "-S", "Fast_Fetch/fast_fetch.py", "serve",
             "--host", "127.0.0.1", "--port", str(self.public)],
            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT)
        try:
            self.wait_until_up()

            for path in ("/api/v1/stats", "/api/v1/app/remote-config", "/",
                         "/client"):
                self.scan(path)
            for page in (1, 2, 3, 250):
                self.scan(f"/api/v1/posts?limit=100&page={page}")
            for ctype in ("movie", "series"):
                self.scan(f"/api/v1/posts?type={ctype}&limit=100")
            for query in ("2024", "hind", "bollywood", "720p", "480p", "anime"):
                self.scan(f"/api/v1/posts?q={urllib.parse.quote(query)}&limit=100")

            # ── the by-media edge ────────────────────────────────────────────
            # It answers with the same rows as `q=`, so it inherits every leak this
            # walk already looks for — plus one it does not: the three-way
            # matched/mismatched/unknown report, which is derived from `cat_*`
            # columns and must not carry a print label or an upstream word either.
            for title in sample_titles:
                quoted = urllib.parse.quote(title)
                self.scan(f"/api/v1/search/by-media?q={quoted}"
                          f"&duration_s=5400&resolution=1080p&limit=20")
                self.scan(f"/api/v1/search/by-media?q={quoted}"
                          f"&language=hindi&resolution=480p&limit=20")
            for hid, title in hidden_titles[:3]:
                status, _, body = self.scan(
                    f"/api/v1/search/by-media?q={urllib.parse.quote(title)}"
                    f"&duration_s=7200", expect=(200, 400), label="hidden by-media")
                # Not "the response must be empty" — a lookalike non-adult title may
                # legitimately share the substring. The rule is the one the rest of
                # the edge follows: the flagged WORK must not come back.
                if status == 200:
                    answered = {r.get("id") for r in json.loads(body).get("results", [])}
                    if hid in answered:
                        self.flag(f"by-media returned hidden post {hid} for {title!r}")
            self.scan("/api/v1/search/by-media?duration_s=5400&resolution=1080p",
                      expect=(400,), label="by-media without a title")
            self.scan("/api/v1/search/by-media?q=a&duration_s=notanumber",
                      expect=(200,), label="by-media with a garbage duration")

            # ── the Home rails edge ──────────────────────────────────────────
            # /api/v1/trending and /api/v1/related answer with the same rows
            # as `q=`, and /api/v1/facets with bare counts, so they inherit
            # every leak this walk already looks for. Two rules of their own:
            # a related seed that is missing or adult answers an empty page
            # (never the catalog, never an error), and a related call
            # without a work_id is a 400.
            self.scan("/api/v1/trending?limit=20")
            self.scan("/api/v1/facets")
            if sample:
                self.scan(f"/api/v1/related?work_id={sample[0]}&limit=20")
            self.scan("/api/v1/related", expect=(400,),
                      label="related without work_id")
            self.scan("/api/v1/related?work_id=abc", expect=(400,),
                      label="related with a non-integer work_id")
            self.scan("/api/v1/related?work_id=999999999", expect=(200,),
                      label="related with a missing seed")
            if hidden:
                status, _, body = self.scan(
                    f"/api/v1/related?work_id={hidden[0]}&limit=20",
                    expect=(200,), label="related with an adult seed")
                if status == 200 and json.loads(body).get("results"):
                    self.flag(f"related returned rows for adult seed {hidden[0]}")

            probed = 0
            for index, post_id in enumerate(sample):
                status, _, body = self.scan(f"/api/v1/posts/{post_id}")
                if status != 200:
                    continue
                detail = json.loads(body)["data"]
                for release in detail["releases"]:
                    for source in release["sources"]:
                        if not probe or index > 10 or probed > 25:
                            continue
                        probed += 1
                        self.scan(f"/api/v1/stream"
                                  f"?id={urllib.parse.quote(source['stream_id'])}"
                                  f"&redirect=0", expect=(200, 404))
                        # The download twin: it is the only route that runs the
                        # shortener waterfall, it hands out a `filename` and a
                        # `mime_type` built from our own row, and `redirect=1`
                        # answers with a `Location` that must be our host or a
                        # configured shortener — never the hoster's own address.
                        self.scan(f"/api/v1/download"
                                  f"?id={urllib.parse.quote(source['stream_id'])}"
                                  f"&redirect=0", expect=(200, 404),
                                  label="download descriptor")
                for key in ("poster_url", "backdrop_urls"):
                    for ref in re.split(r"[,\s]+", str(detail.get(key) or "")):
                        if "api/v1/art" in ref:
                            parsed = urllib.parse.urlparse(ref)
                            self.scan(f"{parsed.path}?{parsed.query}",
                                      expect=(200, 302, 404))
            self.notes.append(f"probed {probed} handles (the JIT resolver is "
                              f"network-bound, so this stays small on one core)")

            # ── the /play edge ───────────────────────────────────────────────
            # The walk never fetched /play, so the recipe-entry exception
            # was unproven on live traffic: a /play bundle is the one
            # place the server deliberately names upstream hosts in a
            # public body, and only a real POST proves the exception
            # holds there while a leak beside it still flags.
            self.probe_play(play_sample)

            for post_id in sample[:8]:
                self.scan(f"/api/m3u?id={post_id}")
            for post_id in hidden:
                self.scan(f"/api/v1/posts/{post_id}", expect=(404,), label="hidden")
                self.scan(f"/api/m3u?id={post_id}")

            for path in ("/api/data", "/api/sitemap?q=a",
                         "/api/fetch?url=https://example.com", "/api/heal?id=1",
                         "/api/health-check?id=1", "/api/v1/rules"):
                self.must_be_404(path, why="operator route")

            for path in (f"/api/v1/stream?id={raw_link}",
                         f"/api/v1/art?id={raw_link}&k=poster"):
                status, _, _ = self.get(self.public, path)
                if status != 400:
                    self.flag(f"public accepted a bare row id: {path} → {status}")

            # Positive control: if the operator port stopped answering with
            # provenance, this sweep would prove nothing at all.
            _, _, op_posts = self.get(self.operator, "/api/v1/posts?limit=20")
            if "source_site" not in op_posts:
                self.flag("operator /api/v1/posts lost its provenance — "
                          "the sweep proves nothing")
            _, _, op_detail = self.get(self.operator, f"/api/v1/posts/{sample[0]}")
            if "final_url" not in op_detail:
                self.flag("operator post detail no longer carries the raw links")
            _, _, op_rules = self.get(self.operator, "/api/v1/rules")
            if "pixeldrain" not in op_rules:
                self.flag("operator /api/v1/rules is empty")

            # And the negative control for the same port. Reaching the socket is not
            # a credential: `/` used to serve the whole dashboard to whoever connected
            # on loopback, and a sweep that only proved the positive half would let
            # that come back unnoticed.
            for path in ("/", "/client", "/api/data", "/api/v1/rules",
                         "/api/v1/stats"):
                status, _, _ = self._get(self.operator, path)
                if status != 401:
                    self.flag(f"operator {path} answered {status} with no credential")

            if export:
                self.sweep_export(conn, db, {int(h) for h in hidden}, hidden_titles)
        finally:
            server.terminate()
            try:
                server.wait(20)
            except subprocess.TimeoutExpired:
                server.kill()
            conn.close()
            if self.harvest_cache and Path(self.harvest_cache).exists():
                Path(self.harvest_cache).unlink()

        print("\n" + "=" * 72)
        for note in self.notes:
            print("[i]", note)
        print(f"[i] hosts named inside public bodies: {sorted(self.url_hosts)}")
        if self.soft:
            print(f"[i] plain-word matches for hand review ({len(self.soft)}):")
            for line in self.soft[:25]:
                print("    ·", line)
        if self.failures:
            print(f"LEAKS: {len(self.failures)}")
            for line in self.failures[:40]:
                print("  x", line)
            return 1
        print(f"OK — the public port named no site, no hoster and no upstream host "
              f"across {len(sample) + 12} sampled posts and every route")
        return 0

    def wait_until_up(self) -> None:
        deadline = time.time() + 240
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", self.public), 1).close()
                socket.create_connection(("127.0.0.1", self.operator), 1).close()
                return
            except OSError:
                time.sleep(0.5)
        raise SystemExit("server did not come up")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True,
                        help="a snapshot of the catalog to project (never the live "
                             "ledger: this opens it read-only but boots a server on it)")
    parser.add_argument("--public", type=int, default=8090)
    parser.add_argument("--operator", type=int, default=8091)
    parser.add_argument("--posts", type=int, default=40,
                        help="random posts to sample on top of one per site")
    parser.add_argument("--probe", action="store_true",
                        help="also resolve a handful of stream handles (network-bound)")
    parser.add_argument("--export", action="store_true",
                        help="also sweep catalog_exporter staging bytes (LANE 3: the "
                             "static JSON is a public surface with no runtime gate)")
    args = parser.parse_args()

    if not Path(args.db).exists():
        print(f"[!] no such database: {args.db}", file=sys.stderr)
        return 2
    sweep = Sweep(args.public, args.operator)
    return sweep.run(args.db, args.probe, args.posts,
                     os.environ.get("RADD_STREAM_SECRET", "sweep-secret-not-production"),
                     export=args.export)


if __name__ == "__main__":
    sys.exit(main())
