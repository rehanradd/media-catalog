# Panel health check — backend-loop item 17 (2026-11-29, ~03:00 PKT)

Branch: `loop-item17-panel-health`, base main `4d1dbd78` (merge PR #1, detail-crash NPE fix).
Worktree: `~/workspace/backend-loop-item17`. No gate run (per item rules: no sweep stop,
no backup copy, no live-tree ff, no service restart, no live DB writes). No live file changed.

## Verdict: HEALTHY, with one docstring-only copy drift to sync at the next panel deploy

- Panel UP: PID 1024646, up 11h11m at check time, `python3 run.py --base-dir ./data-live
  --port 18080 --strict-host --background-jobs` (manual nohup, outside systemd — never
  systemctl-restarted, never killed).
- Login page serves 200 through nginx: `https://raddstream.duckdns.org/admin/login`
  → 200 in 0.54 s, real login HTML ("Log in — Radd Stream Admin").
- Local panel suite green: 18/18 modules, **404/404 tests OK** (see counts below).
- One drift found (cosmetic, zero behaviour impact): the workspace copies under
  `/home/ubuntu/admin-v2-workspace-20261105` are one docstring behind the live tree
  (see §Copy sync). Deploy checklist in §Fix / deploy checklist.

## (a) Copy sync — read-only diffs from the Oracle VM

Compared against the live tree `/opt/radd-stream/AdminV2/` (HEAD `4d1dbd78`, clean):

| copy | result |
|---|---|
| workspace repo copy `AdminV2/` vs live tree | 2 files differ: `admin_v2/backup_guard.py`, `run.py` |
| workspace runtime `admin_v2/` vs live tree `admin_v2/` | 1 file differs: `backup_guard.py` |
| workspace runtime `run.py` vs live tree `run.py` | differs |
| workspace runtime `tests/` vs live tree `tests/` | identical (rc=0) |
| workspace runtime `tools/` vs live tree `tools/` | identical (rc=0) |
| workspace `radd-stream-admin-v2.service` vs live tree | identical (rc=0) |
| workspace repo copy vs workspace runtime copy (`backup_guard.py`, `run.py`) | identical (rc=0) — all four workspace copies agree with each other |

The only diff, both files, is a docstring: the live tree (commit `20e01d0b`,
2026-11-28 05:19 UTC, ancestor of HEAD `4d1dbd78`) says the backup markers live at
`/home/ubuntu/radd-stream-data`; the workspace copies still say `/home/ubuntu`.
No code, no behaviour, no test difference. The running panel predates the docstring
landing (started ~15:40 PKT 28 Nov); the repo copy in this worktree already carries
the new wording (verified: `backup_guard.py:48`, `run.py:25` say `radd-stream-data`).

## (b) Panel test suite — local, in this worktree

`python3 -S AdminV2/tests/test_*.py` from the repo root, `RADD_DATA_DIR` pinned to a
scratch dir (CI's prod-leak pin). 18 modules, 404 tests, all OK, zero failures:

| module | tests | module | tests |
|---|---|---|---|
| test_a10a16.py | 16 | test_orphan.py | 1 |
| test_ads_controls.py | 12 | test_publish_flow.py | 32 |
| test_api.py | 10 (9 + 1 new, see below) | test_publish_redesign.py | 34 |
| test_backup_guard.py | 38 | test_redesign.py | 21 |
| test_domain_check.py | 18 | test_regressions.py | 10 |
| test_e2e.py | 10 | test_tuning_consumers.py | 6 |
| test_host_registry.py | 20 | test_ui_overhaul.py | 17 |
| test_live_real.py | 67 | test_unit.py | 60 |
| test_live_tv_controls.py | 31 | test_vip_grant_atomic.py | 2 |

Total wall time ≈ 8 min on this box. (CI's backend-ci.yml comment says "401 tests";
the executed total at this tip is 404 — the comment is stale by 3, not a failure.)

`Fast_Fetch/test_docs_invariants.py`: OK after the change (count claim updated, see below).

### New test added (strengthening, from this check's own finding)

`AdminV2/tests/test_api.py::TestApi::test_strict_host_gate_at_handle_level` — the
handle-level pin for the 403 below: `AdminApp(strict_host=True)` returns 403
`forbidden` for `GET /admin/login` with a plain loopback Host header, 403 with the
right Host but plain HTTP, and 200 with the login page for Host
`raddstream.duckdns.org` + `X-Forwarded-Proto: https`. The pre-existing
`test_strict_host_rule` only tested the pure `check_strict_host` function. No new
module, so no backend-ci.yml / UNREGISTERED change is needed.

## (c) Panel up — live probes (from the Oracle VM, read-only curls)

| probe | result |
|---|---|
| `curl http://127.0.0.1:18080/` | 404 JSON `not_found` — expected: `/` is not a route |
| `curl http://127.0.0.1:18080/login` | 404 — expected: there is no `/login` route |
| `curl http://127.0.0.1:18080/admin/login` (plain loopback) | **403** `forbidden` — BY DESIGN, see below |
| same, `Host: raddstream.duckdns.org` + `X-Forwarded-Proto: https` | **200**, real login HTML |
| `curl https://raddstream.duckdns.org/admin/login` (via nginx) | **200 in 0.54 s** |
| nginx `location /admin` | proxies to `127.0.0.1:18080`, `Host $http_host` (two server blocks, both) |

The 403 is the strict-host gate, not an outage: `server.py:check_strict_host`
requires `Host == "raddstream.duckdns.org"` AND proto `https` for every `/admin`
path when `--strict-host` is set (which the live process has). A direct loopback
curl sends `Host: 127.0.0.1:18080` over plain HTTP, so it is refused before routing.
The task's "login page 200 expected" premise only holds through nginx (or with the
panel-domain headers); the corrected probe is the 200 above. The new handle-level
test pins this so the next health check reads 403 as known-good.

Live state at check time (02:52–03:00 PKT 29 Nov): VM load 6.48 / 4.45 / 3.16
(sweep + autocrawl merge running — no heavy work started on the VM, per the fleet
guardrail; all test runs were local to the hatch VM), MemAvailable 9,344 MB,
SwapFree 3,939 MB. Catalog counts as briefed (posts 461,654 / download_sources
4,782,947 at 02:48 PKT) were not re-measured — out of scope for this item.

## Blocked

- **GitHub auth (push + CI dispatch).** `gh auth status` to be checked at session end;
  at briefing time all routes were dead (hatch gh 401, VM PAT rejected, device code
  B93E-E340 expired ~02:59). If still dead, the branch stays local and CI runs are
  owed: Backend workflow `398476976`, Android workflow `398476977`, on the exact tip.
  Nothing else is blocked: checks (a)–(c) are all complete from read-only probes
  plus the local suite.

## Fix / deploy checklist (panel deploy route — NOT run by this item)

Drift fix only: re-sync the two stale workspace files from the live tree, then
verify — no code change, no restart strictly required (docstrings only, but the
running process loads them at import, so a restart is the clean way to pick them up;
that restart is the gate coordinator's call, not this item's):

1. On the VM, when no sweep/autocrawl merge is running (fleet guardrail):
   `cp -a /opt/radd-stream/AdminV2/admin_v2/backup_guard.py /opt/radd-stream/AdminV2/run.py`
   into BOTH `/home/ubuntu/admin-v2-workspace-20261105/AdminV2/` and the runtime
   `/home/ubuntu/admin-v2-workspace-20261105/` (four copies must match — AGENTS.md
   "two code copies" rule; `rsync` is not installed, use `cp -a`).
2. Re-run the read-only diff: `diff -rq -x __pycache__` across all four copies vs
   `/opt/radd-stream/AdminV2/` — expect rc=0 everywhere.
3. If the panel is restarted for the docstring pick-up: kill ONLY the exact run.py
   PID (`pgrep -f "^python3 run.py --base-dir"`), re-run the nohup command with the
   six env vars from `/etc/systemd/system/radd-stream-admin-v2.service`, verify
   `/proc/PID/environ`, then re-probe `https://raddstream.duckdns.org/admin/login`
   → 200. Never `systemctl restart` (the unit is inactive; the panel runs outside
   systemd — a systemctl start would double-bind port 18080).

## Gate checklist (for the coordinator — this item ran NO gate)

- [x] (a) All panel copies compared read-only — drift found, docstring-only, §Fix above
- [x] (b) Panel suite green locally — 18/18 modules, 404/404 tests, +1 new test
- [x] (c) Panel up — login 200 via nginx (0.54 s) and via loopback with panel headers
- [x] `test_docs_invariants.py` green after the change
- [x] Health report committed on `loop-item17-panel-health` (this file)
- [x] Session logged in `Fast_Fetch/CONTINUITY.md` (rotation applied, cap kept)
- [ ] Branch pushed + Backend CI (`398476976`) + Android CI (`398476977`) dispatched —
      BLOCKED on GitHub auth; see §Blocked
- [ ] (coordinator) Panel deploy-route sync of the two docstring files at the next window
