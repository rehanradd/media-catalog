# 2026-11-30 — Sweep area (c): background jobs health

Branch `sweep/watchdog-a1-false-crit-20261130` off `cb0c7f8d` (origin/main verified
via `git ls-remote https://github.com/rehanradd/media-catalog.git main`).
Worktree `~/workspace/sweep-jobs-health-20261130`. All checks read-only over SSH
except the fix branch itself. No gate, no merge, no live-tree/service/DB touch.

## Checked — healthy

- **Sweep loop:** wrapper PID 1716317 since 02:08:40 PKT (6h40m at 08:49), child
  `fast_probe.py` PID 1848641 started 08:41:20 (normal batch rotation; earlier
  child 1819161 finished its batch). `/tmp/fast-probe-sweep.log` fresh 08:49:10.
- **Autocrawl:** timer active, last trigger 08:01:41, next 14:00:23. Cycle
  08:02–08:46:58 exit 0/SUCCESS: Step 1 sitemap sync 38,345 posts; Step 2
  crawled 144 new posts across 9 sites; Step 3 merge 255.6s — 2 sites merged,
  24 unchanged, 0 missing, 0 errored.
- **Panel:** run.py PID 1024646 since 28 Nov 15:40, port 18080 listening,
  `https://raddstream.duckdns.org/admin` → 303 in 0.25s (login redirect).
  Direct `:18080/` 404/403 is expected — strict-host, nginx is the front door.
- **API:** PID 1687068 since 00:36, `/api/v1/posts?limit=1` → 200 in 0.89s.
- **Disk / backups in flight:** 22G free; no gate backup running. Latest gate
  backups: `gate-backup-20261130-t5.db` 01:49, `gate-backup-20261129-t3.db`.

## Problem 1 — FIXED on this branch: watchdog A1 false-CRIT

- All three `radd-watchdog@{light,medium,heavy}` services `failed` after every
  run (light 08:45:41, medium 08:05:03, heavy 02:08:46), exit 2, `worst: crit`.
  Timers themselves active and firing.
- Root cause: A1 `check_service()` trusts `systemctl is-active
  radd-stream.service`, which is dead by design — the API runs via nohup
  (`fast_fetch.py serve`, PID 1687068), not the unit. A1 was crit on every run
  since at least 27 Nov (158 crit lines 27–29 Nov, zero exit-0 runs), while A2
  (posts endpoint) answered 200. The watchdog's alert signal was permanently
  red: a real future crit is indistinguishable from this one.
- Fix (`Fast_Fetch/radd_watchdog.py`): unit active → OK with MainPID as before;
  else fall back to `pgrep -f "^[^ ]*python3 -S .*fast_fetch.py serve"` and
  report OK with that PID. The anchor matters: an unanchored pattern also
  matches the bash wrapper (PID 1687066) that launched the API.
- Live proof (read-only, fixed file copied to /tmp on the VM):
  anchored pgrep returns only 1687068; fixed `check_service()` returns
  `('ok', 'nohup serve, PID 1687068 (unit inactive)')`.
- Tests: 4 new `WatchdogA1ServiceDetectionTests` in
  `Fast_Fetch/test_auto_crawl_cron.py` (unit-active OK, dead-unit+live-serve OK,
  dead-unit+no-process CRIT, pgrep pattern matches serve not wrapper).
  Placement note in the file: the watchdog has no own suite and the CI drift
  guard fails any new `test_*.py` without a workflow step — a file this lane
  may not touch — so the tests live with the pipeline-cycle tests until a lane
  that may touch `.github/workflows/backend-ci.yml` promotes them to
  `test_radd_watchdog.py` + a run step.
- Local: `test_auto_crawl_cron.py` 20/20 OK, `test_ci_manifest.py` 10/10 OK.
  Repo file verified identical to the live VM file before editing.
- Follow-up (not this branch): A17 reads `journalctl -u radd-stream.service`,
  which is empty while the unit is dead — real API errors in /tmp/radd-api.log
  are invisible to the watchdog. Same class of unit-vs-nohup mismatch.

## Problem 2 — FOUND, no code fix: daily HF slim backup failed today

- `radd-backup-hf.service` failed 04:26:17, exit 1: `refusing to start:
  staging + output need 22.22 GiB, 21.71 GiB free on /tmp /
  /home/ubuntu/radd-stream-backups. Set RADD_BACKUP_STAGING to a filesystem
  with room, or prune /home/ubuntu/radd-stream-backups.`
- Nov 29 run 03:42→05:15 finished successfully; today is the first failure.
  The guard (`backup_manager.py::_check_space`, need = 2x source DB bytes)
  worked as designed — it refused safely instead of filling the disk.
  Proximate cause is disk pressure from the held T5 gate backup (12.4 GB,
  01:49) on a 22G-free disk. Remedy is ops, not code: disk headroom / rotation
  after the T5 gate lands. No branch; needs a parent/ops decision.

## Observation — B12 warn, no fix

- `projected_at` ~52h stale (frozen 27 Nov 23:36:57); B12 warns on every tier.
  No scheduled projection refresh found; plausibly tied to the in-flight T5
  repair rewriting works. Watch after T5 lands; no code change proposed.
