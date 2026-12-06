"""Tests for the panel host-registry feature (2026-11-18).

The admin panel edits host_registry.json — the same file the prober
and the resolver read — so the operator can fix a moved download
host himself. Fixtures are MOCK only; no real credential, token, or
URL is used anywhere in these tests.

Pinned here:
* list/get read the JSON through the live store (no admin-DB table);
  an unknown host 404s; no live store means LiveUnavailable;
* validate is a dry run (nothing is written) and reports the
  checker's verdict;
* apply writes the entry atomically, takes a backup before the
  first live write, and audits the change; a failed check refuses
  unless force is set, and a force-saved entry is recorded
  unverified (never applied at serve time);
* writes are owner-only (an auditor is refused), and the routes
  enforce auth + CSRF the same way the domains routes do.
"""
import glob
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import make_service  # noqa: E402
from admin_v2.errors import ApiError  # noqa: E402
from admin_v2.live_stores import LiveStores, LiveUnavailable  # noqa: E402
from admin_v2.server import AdminApp  # noqa: E402
from admin_v2.services import annotate_host_health  # noqa: E402


def good_host_checker(old_host, new_host):
    return {"ok": True, "method": "root-redirect",
            "detail": "https://%s/ -> https://%s/" % (old_host, new_host)}


def bad_host_checker(old_host, new_host):
    return {"ok": False, "method": None,
            "detail": "%s does not redirect to %s" % (old_host, new_host)}


def _seed_registry(path):
    data = {
        "version": "2.0",
        "updated_at": "2026-11-18T00:00:00Z",
        "hosts": {
            "hubcloud.ist": {
                "current_domain": "hubcloud.mov",
                "evidence": "audit-confirmed",
                "status": "active",
                "last_verified": "2026-11-18T00:00:00Z",
                "verified_by": "audit",
                "rows_affected": 167866,
                "dead_rows": 929,
                "known_mirrors": ["https://hubcloud.mov"],
                "rotation_history": [
                    {"domain": "hubcloud.mov", "first_seen": "2026-11-18T00:00:00Z",
                     "last_seen": "2026-11-18T00:00:00Z", "status": "active",
                     "evidence": "audit-confirmed"}],
            },
            "mobilejsr.com": {
                "current_domain": "",
                "evidence": "audit-dead",
                "status": "dead",
                "last_verified": "2026-11-18T00:00:00Z",
                "verified_by": "audit",
                "rows_affected": 110092,
                "dead_rows": 1961,
                "known_mirrors": [],
                "rotation_history": [],
            },
        },
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    return data


class ApiClient:
    """Minimal JSON client over AdminApp.handle (mirrors test_api.py)."""

    def __init__(self, app):
        self.app = app
        self.cookie = None
        self.csrf = None

    def call(self, method, path, body=None, headers=None, raw_headers=None):
        h = {"Content-Type": "application/json"}
        if self.cookie:
            h["Cookie"] = self.cookie
        if self.csrf:
            h["X-CSRF-Token"] = self.csrf
        if headers:
            h.update(headers)
        if raw_headers is not None:
            h = raw_headers
        data = json.dumps(body).encode() if body is not None else b""
        status, ctype, payload, cookie, location = self.app.handle(
            method, path, {}, h, data)
        if cookie:
            self.cookie = cookie.split(";")[0]
        out = payload.decode()
        try:
            parsed = json.loads(out)
        except Exception:
            parsed = {"_html": out}
        return status, parsed, location

    def login(self, username="owner", password="correct horse battery staple"):
        status, data, _ = self.call("POST", "/admin/login",
                                    {"username": username, "password": password})
        assert status == 200, data
        self.csrf = data["data"]["csrf_token"]
        return data


class TestHostRegistryService(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="host-reg-panel-")
        self.reg_path = os.path.join(self.tmpdir, "host_registry.json")
        _seed_registry(self.reg_path)
        self.svc, self.owner, self.auditor = make_service()
        self.svc.live = LiveStores(host_registry_path=self.reg_path)

    def test_list_hosts(self):
        res = self.svc.list_hosts(self.owner)
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["hosts"][0]["old_host"], "hubcloud.ist")
        self.assertEqual(res["hosts"][0]["current_domain"], "hubcloud.mov")
        self.assertEqual(res["hosts"][1]["status"], "dead")

    def test_list_hosts_carries_health_flags(self):
        """Block 4: the seeded 18 Nov mappings are stale by now, and
        the dead mobilejsr mapping still holds rows. Flags are
        display only — the mappings themselves are untouched."""
        res = self.svc.list_hosts(self.owner)
        by_old = {h["old_host"]: h for h in res["hosts"]}
        codes = {k: [f["code"] for f in v.get("flags", [])]
                 for k, v in by_old.items()}
        self.assertIn("STALE", codes["hubcloud.ist"])
        self.assertIn("STALE", codes["mobilejsr.com"])
        self.assertIn("DEAD-WITH-ROWS", codes["mobilejsr.com"])
        self.assertEqual(res["flagged_count"], 2)
        # The flags changed nothing about the mappings.
        self.assertEqual(by_old["hubcloud.ist"]["current_domain"], "hubcloud.mov")
        self.assertEqual(by_old["mobilejsr.com"]["status"], "dead")

    def test_get_host_and_unknown_404(self):
        got = self.svc.get_host(self.owner, "hubcloud.ist")
        self.assertEqual(got["current_domain"], "hubcloud.mov")
        self.assertEqual(got["rows_affected"], 167866)
        with self.assertRaises(ApiError):
            self.svc.get_host(self.owner, "nope.example")

    def test_list_requires_live_store(self):
        self.svc.live = None
        with self.assertRaises(LiveUnavailable):
            self.svc.list_hosts(self.owner)

    def test_validate_is_dry_run(self):
        res = self.svc.validate_host(self.owner, "hubcloud.ist",
                                     {"new_host": "hubcloud.new"},
                                     checker=good_host_checker)
        self.assertTrue(res["ok"])
        self.assertEqual(res["method"], "root-redirect")
        # Nothing was written: the entry still points at .mov.
        self.assertEqual(
            self.svc.get_host(self.owner, "hubcloud.ist")["current_domain"],
            "hubcloud.mov")

    def test_validate_reports_failure(self):
        res = self.svc.validate_host(self.owner, "hubcloud.ist",
                                     {"new_host": "hubcloud.new"},
                                     checker=bad_host_checker)
        self.assertFalse(res["ok"])
        self.assertIn("does not redirect", res["detail"])

    def test_validate_without_checker_cannot_pass(self):
        res = self.svc.validate_host(self.owner, "hubcloud.ist",
                                     {"new_host": "hubcloud.new"})
        self.assertFalse(res["ok"])
        self.assertIn("no checker wired", res["detail"])

    def test_apply_writes_active_and_backs_up(self):
        res = self.svc.apply_host(self.owner, "hubcloud.ist",
                                  {"new_host": "hubcloud.new"},
                                  checker=good_host_checker)
        self.assertEqual(res["current_domain"], "hubcloud.new")
        self.assertEqual(res["previous_domain"], "hubcloud.mov")
        self.assertEqual(res["status"], "active")
        self.assertEqual(res["evidence"], "manual")
        self.assertIsNotNone(res["backup"])
        self.assertEqual(len(glob.glob(self.reg_path + ".bak-*")), 1)
        got = self.svc.get_host(self.owner, "hubcloud.ist")
        self.assertEqual(got["current_domain"], "hubcloud.new")
        self.assertEqual(got["verified_by"], "panel")
        # The audit trail records the change.
        row = self.svc.admin.execute(
            "SELECT * FROM admin_audit_log WHERE action='host.apply' "
            "ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(row)

    def test_apply_adds_new_mapping_from_body(self):
        res = self.svc.apply_host(self.owner, None,
                                  {"old_host": "fresh.old",
                                   "new_host": "fresh.new"},
                                  checker=good_host_checker)
        self.assertEqual(res["old_host"], "fresh.old")
        self.assertEqual(res["status"], "active")
        self.assertEqual(
            self.svc.get_host(self.owner, "fresh.old")["current_domain"],
            "fresh.new")

    def test_apply_failed_check_refuses_without_force(self):
        with self.assertRaises(ApiError):
            self.svc.apply_host(self.owner, "hubcloud.ist",
                                {"new_host": "hubcloud.new"},
                                checker=bad_host_checker)
        self.assertEqual(
            self.svc.get_host(self.owner, "hubcloud.ist")["current_domain"],
            "hubcloud.mov")

    def test_apply_failed_check_with_force_records_unverified(self):
        res = self.svc.apply_host(self.owner, "hubcloud.ist",
                                  {"new_host": "hubcloud.new", "force": True},
                                  checker=bad_host_checker)
        self.assertEqual(res["status"], "unverified")
        self.assertEqual(res["evidence"], "manual-unverified")
        got = self.svc.get_host(self.owner, "hubcloud.ist")
        self.assertEqual(got["status"], "unverified")
        self.assertEqual(got["verified_by"], "panel-force")

    def test_apply_is_owner_only(self):
        with self.assertRaises(ApiError):
            self.svc.apply_host(self.auditor, "hubcloud.ist",
                                {"new_host": "hubcloud.new"},
                                checker=good_host_checker)

    def test_list_is_readable_by_auditor(self):
        res = self.svc.list_hosts(self.auditor)
        self.assertEqual(res["count"], 2)


class TestHostRegistryRoutes(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="host-reg-routes-")
        self.reg_path = os.path.join(self.tmpdir, "host_registry.json")
        _seed_registry(self.reg_path)
        self.svc, self.owner, self.auditor = make_service()
        self.svc.live = LiveStores(host_registry_path=self.reg_path)
        self.app = AdminApp(self.svc, host_checker=good_host_checker)
        self.client = ApiClient(self.app)
        self.client.login()

    def test_unauthenticated_hosts_401(self):
        anon = ApiClient(self.app)
        status, data, _ = anon.call("GET", "/admin/api/v2/hosts",
                                    raw_headers={})
        self.assertEqual(status, 401)

    def test_list_route(self):
        status, data, _ = self.client.call("GET", "/admin/api/v2/hosts")
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["count"], 2)

    def test_get_route(self):
        status, data, _ = self.client.call(
            "GET", "/admin/api/v2/hosts/hubcloud.ist")
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["current_domain"], "hubcloud.mov")

    def test_validate_route(self):
        status, data, _ = self.client.call(
            "POST", "/admin/api/v2/hosts/hubcloud.ist/validate",
            {"new_host": "hubcloud.new"})
        self.assertEqual(status, 200)
        self.assertTrue(data["data"]["ok"])

    def test_apply_route(self):
        status, data, _ = self.client.call(
            "POST", "/admin/api/v2/hosts/hubcloud.ist/apply",
            {"new_host": "hubcloud.new"})
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["current_domain"], "hubcloud.new")

    def test_add_route(self):
        status, data, _ = self.client.call(
            "POST", "/admin/api/v2/hosts",
            {"old_host": "fresh.old", "new_host": "fresh.new"})
        self.assertEqual(status, 200)
        self.assertEqual(data["data"]["old_host"], "fresh.old")

    def test_hosts_page_renders(self):
        status, data, _ = self.client.call("GET", "/admin/hosts")
        self.assertEqual(status, 200)
        self.assertIn("hubcloud.ist", data["_html"])
        self.assertIn("hubcloud.mov", data["_html"])
        self.assertIn("Add a mapping", data["_html"])

    def test_hosts_page_without_live_store(self):
        self.svc.live = None
        status, data, _ = self.client.call("GET", "/admin/hosts")
        self.assertEqual(status, 200)
        self.assertIn("not available", data["_html"])



# --- Block 4 (2026-12-02): host-health flags. Merged here
# from test_block4_health.py so CI runs these tests.

NOW = int(datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc).timestamp())

# The audit-shape hosts (2 Dec 2026 audit): the 18 Nov 13:17 batch,
# the audit-dead-sample still Active, the dead hosts holding rows,
# the vcloud pair, the unverified Actives — plus one clean host.
AUDIT_HOSTS = [
    {"old_host": "embed.jiofiles.pics", "current_domain": "movienestbd.click",
     "status": "active", "evidence": "audit-dead-sample",
     "last_verified": "2026-11-18T13:17:00Z", "verified_by": "audit-20261118",
     "rows_affected": 43158},
    {"old_host": "mobilejsr.com", "current_domain": "",
     "status": "dead", "evidence": "audit-dead",
     "last_verified": "2026-11-18T13:17:00Z", "verified_by": "audit-20261118",
     "rows_affected": 110092},
    {"old_host": "uploadhub.dad", "current_domain": "",
     "status": "dead", "evidence": "audit-dead",
     "last_verified": "2026-11-18T13:17:00Z", "verified_by": "audit-20261118",
     "rows_affected": 22853},
    {"old_host": "vcloud.beer", "current_domain": "vcloud.my",
     "status": "active", "evidence": "prober",
     "last_verified": "2026-11-29T08:45:32Z", "verified_by": "domain-doctor-20261121",
     "rows_affected": 237014},
    {"old_host": "vcloud.my", "current_domain": "vcloud.beer",
     "status": "active", "evidence": "parked-sweep",
     "last_verified": "2026-11-29T08:45:32Z", "verified_by": "parked-sweep",
     "rows_affected": 0},
    {"old_host": "gofile.io", "current_domain": "",
     "status": "active", "evidence": "",
     "last_verified": "", "verified_by": "",
     "rows_affected": 0},
    {"old_host": "clean.example", "current_domain": "clean.new",
     "status": "active", "evidence": "prober",
     "last_verified": "2026-12-02T11:00:00Z", "verified_by": "prober",
     "rows_affected": 100},
]


def _codes(host):
    return [f["code"] for f in host.get("flags", [])]


class TestHostHealthFlags(unittest.TestCase):
    def test_all_five_audit_flags(self):
        flagged = annotate_host_health(AUDIT_HOSTS, now=NOW)
        by_old = {h["old_host"]: h for h in flagged}
        self.assertEqual(_codes(by_old["embed.jiofiles.pics"]),
                         ["STALE", "AUDIT-DEAD-ACTIVE"])
        self.assertEqual(_codes(by_old["mobilejsr.com"]),
                         ["STALE", "DEAD-WITH-ROWS"])
        self.assertEqual(_codes(by_old["uploadhub.dad"]),
                         ["STALE", "DEAD-WITH-ROWS"])
        self.assertEqual(_codes(by_old["vcloud.beer"]), ["CIRCULAR"])
        self.assertEqual(_codes(by_old["vcloud.my"]), ["CIRCULAR"])
        self.assertEqual(_codes(by_old["gofile.io"]), ["UNVERIFIED-ACTIVE"])
        self.assertEqual(_codes(by_old["clean.example"]), [])

    def test_stale_boundary_is_seven_days(self):
        host = {"old_host": "x.example", "current_domain": "y.example",
                "status": "active", "evidence": "prober",
                "last_verified": "2026-11-25T12:00:00Z", "rows_affected": 1}
        self.assertEqual(_codes(annotate_host_health([host], now=NOW)[0]), [])
        host["last_verified"] = "2026-11-25T11:59:59Z"
        self.assertEqual(_codes(annotate_host_health([host], now=NOW)[0]),
                         ["STALE"])

    def test_unparseable_last_verified_earns_no_stale_flag(self):
        host = {"old_host": "x.example", "current_domain": "y.example",
                "status": "active", "evidence": "prober",
                "last_verified": "not-a-date", "rows_affected": 1}
        self.assertEqual(_codes(annotate_host_health([host], now=NOW)[0]), [])

    def test_dead_with_zero_rows_is_not_flagged(self):
        host = {"old_host": "x.example", "current_domain": "",
                "status": "dead", "evidence": "audit-dead",
                "last_verified": "2026-12-02T11:00:00Z", "rows_affected": 0}
        self.assertEqual(_codes(annotate_host_health([host], now=NOW)[0]), [])

    def test_flags_do_not_change_the_mapping(self):
        before = json.dumps(AUDIT_HOSTS, sort_keys=True)
        annotate_host_health(AUDIT_HOSTS, now=NOW)
        self.assertEqual(json.dumps(AUDIT_HOSTS, sort_keys=True), before)

class TestHostHealthPages(unittest.TestCase):
    """Block 4: the Hosts page renders the health flags."""

    def test_hosts_page_shows_flag_codes(self):
        tmp = tempfile.mkdtemp(prefix="adminv2-block4-hosts-")
        reg_path = os.path.join(tmp, "host_registry.json")
        with open(reg_path, "w", encoding="utf-8") as fh:
            json.dump({"version": "2.0", "hosts": {
                h["old_host"]: {k: v for k, v in h.items() if k != "old_host"}
                for h in AUDIT_HOSTS}}, fh)
        svc, owner, _aud = make_service()
        svc.live = LiveStores(host_registry_path=reg_path)
        res = svc.list_hosts(owner)
        # list_hosts annotates with the REAL clock (services.NOW), while
        # the fixture's last_verified dates are fixed — so the STALE count
        # moves as the wall clock passes the 7-day boundary for a fixture
        # host. The vcloud pair (verified 2026-11-29T08:45:32Z) crossed it
        # on 2026-12-06T08:45:32Z: branch-tip Backend CI at 08:17 UTC saw
        # 3, the main merge CI at 09:26 UTC saw 5 — same code, same
        # fixture. Derive the expectation from the annotator at the same
        # real now instead of hardcoding a count that rots; this still
        # proves list_hosts applies the annotator's flags. (The same rot
        # would have broken the hardcoded flagged count next, when
        # clean.example crosses on 2026-12-09.)
        now = int(datetime.now(timezone.utc).timestamp())
        expected = annotate_host_health(AUDIT_HOSTS, now=now)
        exp_stale = sum(1 for h in expected if "STALE" in _codes(h))
        exp_flagged = sum(1 for h in expected if h.get("flags"))
        self.assertEqual(res["count"], 7)
        self.assertEqual(res["flagged_count"], exp_flagged)
        self.assertEqual(res["flag_counts"]["STALE"], exp_stale)
        self.assertEqual(res["flag_counts"]["CIRCULAR"], 2)
        login = svc.login("owner", "correct horse battery staple")
        app = AdminApp(svc)
        headers = {"Cookie": "admin_session=%s" % login["session_token"],
                   "Host": "127.0.0.1"}
        status, _ctype, payload, _cookie, _loc = app.handle(
            "GET", "/admin/hosts", {}, headers, b"")
        self.assertEqual(status, 200)
        html = payload.decode()
        self.assertIn("Host health", html)
        self.assertIn("%d of 7 mappings flagged" % exp_flagged, html)
        self.assertIn("STALE", html)
        self.assertIn("CIRCULAR", html)
        self.assertIn("UNVERIFIED-ACTIVE", html)
        self.assertIn("audit-dead-sample", html)
        # The validate/apply forms are untouched.
        self.assertIn("Validate host", html)
        self.assertIn("Apply host", html)
        self.assertIn("Add a mapping", html)

if __name__ == "__main__":
    unittest.main()
