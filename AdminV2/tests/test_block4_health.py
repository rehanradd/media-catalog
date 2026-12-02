"""Block 4: host-health flags, catalog stats, and the v0/v3 trace.

Every test runs against TEMP fixtures (a temp host registry, a temp
catalog DB). No test touches a live DB, the live registry, or the
network. Fixtures are MOCK only; no real credential, token, or URL
is used anywhere in these tests.

Pinned here:
* host flags: STALE (>7 days since last_verified), AUDIT-DEAD-ACTIVE
  (evidence says dead yet Active), DEAD-WITH-ROWS (a dead mapping
  still holding rows), CIRCULAR (two mappings pointing at each
  other), UNVERIFIED-ACTIVE (Active with no domain, no evidence,
  0 rows). Flags are display only — list_hosts never changes a
  mapping, and a clean host earns no flags.
* catalog stats: posts / works / download_sources from the same
  catalog_counts() the Dashboard reads; newest-post age from the
  newest posts row; per-host download_sources counts grouped by
  service. Missing tables yield honest empties, never an error.
* v0/v3 trace: a panel history at v3 with a live catalog row still
  at v0 (the 15 Nov publish predates the 25 Nov publish change that
  stamps the live row) makes get_live report live_catalog_version 0
  and the Live page name the gap; the next publish stamps the live
  row at v4 and the versions agree again.
"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from helpers import make_service, TEST_TOTP_KEY  # noqa: E402
from admin_v2.live_stores import LiveStores  # noqa: E402
from admin_v2.server import AdminApp  # noqa: E402
from admin_v2.services import Service, annotate_host_health  # noqa: E402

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


CATALOG_DDL = """
CREATE TABLE posts (id INTEGER PRIMARY KEY, url TEXT UNIQUE,
  title TEXT, is_18_plus INTEGER, created_at TEXT);
CREATE TABLE cat_works (id INTEGER PRIMARY KEY, is_18_plus INTEGER);
CREATE TABLE download_sources (id INTEGER PRIMARY KEY,
  service TEXT, status TEXT, is_resumable INTEGER);
"""


class CatalogBase(unittest.TestCase):
    def _catalog_service(self, seed=True):
        self.tmp = tempfile.mkdtemp(prefix="adminv2-block4-")
        self.catalog_path = os.path.join(self.tmp, "catalog.db")
        conn = sqlite3.connect(self.catalog_path)
        conn.executescript(CATALOG_DDL)
        if seed:
            now = datetime.now(timezone.utc)
            stamp = now.strftime("%Y-%m-%d %H:%M:%S")
            old = "2026-11-01 00:00:00"
            conn.execute("INSERT INTO posts (id, url, title, created_at) "
                         "VALUES (1, 'https://x/1', 'Old', ?)", (old,))
            conn.execute("INSERT INTO posts (id, url, title, created_at) "
                         "VALUES (2, 'https://x/2', 'New', ?)", (stamp,))
            conn.execute("INSERT INTO cat_works (id, is_18_plus) VALUES (1, 0)")
            for i, svc in enumerate(["hubcloud", "hubcloud", "vcloud",
                                     "hubcloud", "gofile"]):
                conn.execute(
                    "INSERT INTO download_sources (id, service, status, is_resumable) "
                    "VALUES (?, ?, 'active', 0)", (i + 1, svc))
        conn.commit()
        conn.close()
        self.live = LiveStores(catalog_path=self.catalog_path)
        self.svc = Service(os.path.join(self.tmp, "admin"),
                           totp_key=TEST_TOTP_KEY, live=self.live)
        owner_id = self.svc.create_owner("owner", "correct horse battery staple")
        self.owner = {"id": owner_id, "username": "owner", "role": "owner"}
        return self.svc


class TestCatalogStats(CatalogBase):
    def test_counts_newest_age_and_per_host(self):
        self._catalog_service()
        stats = self.live.catalog_stats()
        self.assertTrue(stats["available"])
        self.assertEqual(stats["posts"], 2)
        self.assertEqual(stats["works"], 1)
        self.assertEqual(stats["download_sources"], 5)
        self.assertEqual(stats["newest_post_id"], 2)
        self.assertIsNotNone(stats["newest_post_age_h"])
        self.assertGreaterEqual(stats["newest_post_age_h"], 0)
        self.assertLess(stats["newest_post_age_h"], 1)
        self.assertEqual(stats["per_host"],
                         [{"service": "hubcloud", "rows": 3},
                          {"service": "gofile", "rows": 1},
                          {"service": "vcloud", "rows": 1}])
        self.assertEqual(stats["per_host_total"], 3)

    def test_missing_tables_are_honest_empties(self):
        self._catalog_service(seed=False)
        stats = self.live.catalog_stats()
        self.assertTrue(stats["available"])
        self.assertEqual(stats["posts"], 0)
        self.assertIsNone(stats["newest_post_id"])
        self.assertIsNone(stats["newest_post_age_h"])
        self.assertEqual(stats["per_host"], [])
        self.assertEqual(stats["per_host_total"], 0)

    def test_data_health_carries_catalog(self):
        self._catalog_service()
        out = self.svc.data_health(self.owner)
        self.assertTrue(out["available"])
        cat = out["catalog"]
        self.assertTrue(cat["available"])
        self.assertEqual(cat["posts"], 2)
        self.assertEqual(cat["download_sources"], 5)
        self.assertEqual(cat["newest_post_id"], 2)

    def test_data_health_without_live_catalog(self):
        svc, owner, _aud = make_service()
        out = svc.data_health(owner)
        self.assertFalse(out["available"])
        self.assertEqual(out["catalog"], {"available": False})


FULL_DDL = """
CREATE TABLE app_remote_config (id INTEGER PRIMARY KEY CHECK (id = 1),
  pak_till_id TEXT NOT NULL DEFAULT '', pak_jazzcash_number TEXT NOT NULL DEFAULT '',
  pak_easypaisa_number TEXT NOT NULL DEFAULT '', pak_raast_id TEXT NOT NULL DEFAULT '',
  vip_monthly_pkr INTEGER NOT NULL DEFAULT 200, vip_yearly_pkr INTEGER NOT NULL DEFAULT 1500,
  monetag_zone_id TEXT NOT NULL DEFAULT '', adsterra_tag_id TEXT NOT NULL DEFAULT '',
  shrinkme_api_token TEXT NOT NULL DEFAULT '', droplink_api_token TEXT NOT NULL DEFAULT '',
  updated_at INTEGER NOT NULL DEFAULT 0, maintenance_mode INTEGER NOT NULL DEFAULT 0,
  apk_update_url TEXT NOT NULL DEFAULT '', feature_downloads INTEGER NOT NULL DEFAULT 1,
  feature_pure_cinema INTEGER NOT NULL DEFAULT 1, feature_chromecast INTEGER NOT NULL DEFAULT 1,
  feature_quality_gate INTEGER NOT NULL DEFAULT 0);
"""


class LivePageBase(unittest.TestCase):
    def _live_service(self):
        self.tmp = tempfile.mkdtemp(prefix="adminv2-block4-live-")
        self.catalog_path = os.path.join(self.tmp, "catalog.db")
        conn = sqlite3.connect(self.catalog_path)
        conn.executescript(FULL_DDL)
        conn.execute("INSERT INTO app_remote_config (id) VALUES (1)")
        conn.commit()
        conn.close()
        self.live = LiveStores(catalog_path=self.catalog_path)
        self.svc = Service(os.path.join(self.tmp, "admin"),
                           totp_key=TEST_TOTP_KEY, live=self.live)
        owner_id = self.svc.create_owner("owner", "correct horse battery staple")
        self.owner = {"id": owner_id, "username": "owner", "role": "owner"}
        res = self.svc.login("owner", "correct horse battery staple")
        self.app = AdminApp(self.svc)
        self.session = res["session_token"]
        self.csrf = res["csrf_token"]
        return self.svc

    def _get_page(self, path):
        headers = {"Cookie": "admin_session=%s" % self.session,
                   "Host": "127.0.0.1"}
        return self.app.handle("GET", path, {}, headers, b"")

    def _catalog_row(self):
        conn = sqlite3.connect(self.catalog_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM app_remote_config WHERE id=1").fetchone()
        conn.close()
        return row


class TestServingVersionTrace(LivePageBase):
    def test_v3_published_but_live_row_v0_names_the_gap(self):
        """The live state: panel history v3, live catalog row never
        stamped (v0) — the pre-25-Nov publish wrote no live row."""
        self._live_service()
        self.svc._record_versioned_snapshot(self.owner["id"], expected_version=3)
        row = self._catalog_row()
        self.assertEqual(row["config_version"], 0)
        live = self.svc.get_live(self.owner)
        self.assertEqual(live["live"]["config_version"], 3)
        self.assertEqual(live["live_catalog_version"], 0)
        status, _ctype, payload, _cookie, _loc = self._get_page("/admin/live")
        self.assertEqual(status, 200)
        html = payload.decode()
        self.assertIn("app serving v0", html)
        self.assertIn("App serving v0, panel published v3", html)
        self.assertIn("stamps the live row at v4", html)

    def test_next_publish_stamps_the_live_row_and_closes_the_gap(self):
        self._live_service()
        self.svc._record_versioned_snapshot(self.owner["id"], expected_version=3)
        out = self.svc.publish_remote_config(self.owner, {"confirm": True})
        self.assertEqual(out["config_version"], 4)
        self.assertEqual(self._catalog_row()["config_version"], 4)
        live = self.svc.get_live(self.owner)
        self.assertEqual(live["live_catalog_version"], 4)
        self.assertEqual(live["live"]["config_version"], 4)
        status, _ctype, payload, _cookie, _loc = self._get_page("/admin/live")
        self.assertEqual(status, 200)
        html = payload.decode()
        self.assertIn("app serving v4", html)
        self.assertNotIn("App serving v0, panel published v3", html)

    def test_versions_in_agreement_show_no_gap_card(self):
        self._live_service()
        self.svc.publish_remote_config(self.owner, {"confirm": True})
        live = self.svc.get_live(self.owner)
        self.assertEqual(live["live_catalog_version"],
                         live["live"]["config_version"])
        _s, _c, payload, _k, _l = self._get_page("/admin/live")
        self.assertNotIn("panel published v", payload.decode())


class TestPages(CatalogBase):
    def _page_service(self):
        self._catalog_service()
        res = self.svc.login("owner", "correct horse battery staple")
        self.app = AdminApp(self.svc)
        self.session = res["session_token"]
        return self.app

    def _get_page(self, path):
        headers = {"Cookie": "admin_session=%s" % self.session,
                   "Host": "127.0.0.1"}
        return self.app.handle("GET", path, {}, headers, b"")

    def test_data_health_page_shows_catalog_stats(self):
        self._page_service()
        status, _ctype, payload, _cookie, _loc = self._get_page("/admin/data-health")
        self.assertEqual(status, 200)
        html = payload.decode()
        self.assertIn("Catalog stats", html)
        self.assertIn("Posts: 2", html)
        self.assertIn("Download sources: 5", html)
        self.assertIn("Newest post #2", html)
        self.assertIn("hubcloud", html)
        self.assertIn("3 services total", html)

    def test_data_health_page_without_live_catalog(self):
        svc, owner, _aud = make_service()
        res = svc.login("owner", "correct horse battery staple")
        app = AdminApp(svc)
        headers = {"Cookie": "admin_session=%s" % res["session_token"],
                   "Host": "127.0.0.1"}
        status, _ctype, payload, _cookie, _loc = app.handle(
            "GET", "/admin/data-health", {}, headers, b"")
        self.assertEqual(status, 200)
        self.assertIn("No live catalog or ledger is wired", payload.decode())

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
        self.assertEqual(res["count"], 7)
        self.assertEqual(res["flagged_count"], 6)
        self.assertEqual(res["flag_counts"]["STALE"], 3)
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
        self.assertIn("6 of 7 mappings flagged", html)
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
