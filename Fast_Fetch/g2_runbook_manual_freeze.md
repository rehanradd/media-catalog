# G2.2 — Manual freeze runbook (pre-daemon backup spike)

**Gate:** G2.2 (Phase 0). **Applies to:** the backup spike (G2.1) and any backup taken before the scheduler daemon exists. Once the daemon lands, it owns the pause and this runbook is retired (the daemon takes over the pause — see §0.6).

**Time-box:** the spike is budgeted as a gate with a real time-box, not a calendar day (Claude final confirmation). Spike time-box: **6 hours wall-clock from freeze to report** (01:12–07:12 PKT 6 Dec 2026 for this run). An overrun is information, not a plan failure.

## 0. Why a manual freeze exists

§0.6 says "the scheduler daemon pauses ledger writes", but §0.6 runs first and the daemon lands later (Claude flag 10 — dependency inversion). Until the daemon exists, the pause is manual: stop the writers, verify none remain, hold the orchestrator flock, then checkpoint. The spike must not pass on a quiet box and fail in production — every step below is verified, not assumed.

## 1. Writers that must be stopped (inventory, verified 6 Dec 01:12 PKT)

| Writer | Process / trigger | How it is stopped |
|---|---|---|
| Sweep (fast_probe + link_state_runner) | `radd-sweep.service` (fast_probe PID 788443) | `/tmp/fast-probe-sweep.stop` created FIRST, then `sudo systemctl stop radd-sweep.service`; verify with `pgrep -f fast_probe` + `ps -p` |
| Autocrawl / merge fleet (merge_fleet.py, merge_catalogs, import_*.py) | `radd-autocrawl.timer` (~02:00/08:00/14:00/20:00) | `sudo systemctl stop radd-autocrawl.timer`; verify no `merge_fleet` / `auto_crawl` / `import_` process is running; **never SIGTERM a merge/crawl — wait for the cycle to end** |
| API tap-time writes | `fast_fetch.py serve` (PID 773825) writes `resolved_cache` into the catalog DB on resolution (`fast_fetch.py:11085` → `record_resolved_cache`) | The API is NOT stopped (G2.6 measures p95 while it serves). At spike hours traffic is near zero; the script monitors WAL size + DB mtime/size during the stream and flags any change. If a write lands mid-stream, the drill's integrity_check + counts-vs-manifest arbitrates — a torn stream fails the drill, and the spike fails honestly. The prefetch worker (also a `resolved_cache` writer) is stopped if running. |
| Watchdog | `radd_watchdog.py` | Read-only against the catalog DB; included in the pgrep check, never a writer. If it is mid-run, wait for it to finish. |
| Panel (run.py, PID 2992889) | reads `user_state.db`; catalog reads only | Not stopped. Included in the pgrep check for completeness. |

No other process may open the catalog DB for writing. The spike script (`/home/ubuntu/g2-spike.py`) takes the inventory with `pgrep` and refuses to proceed while any writer is live.

## 2. The freeze (in order — order matters, Claude final confirmation)

1. **Create the stop file:** `touch /tmp/fast-probe-sweep.stop` (prevents the autocrawl guard from restarting the sweep mid-spike).
2. **Stop the sweep:** `sudo systemctl stop radd-sweep.service`. Verify: `pgrep -f fast_probe` empty (confirm any hit with `ps -p` — a hit can be your own SSH command string; use bracket patterns `[f]ast_probe`).
3. **Stop the autocrawl timer:** `sudo systemctl stop radd-autocrawl.timer`. Verify: `systemctl list-timers radd-autocrawl.timer` shows no NEXT fire inside the spike window.
4. **Verify no writer is running:** `pgrep -af '[f]ast_probe|[l]ink_state_runner|[m]erge_fleet|[m]erge_catalogs|[a]uto_crawl|[p]refetch_worker|[i]mport_|[c]atalog_v2.py'` — must be empty. If a merge/crawl is running, WAIT for it to end (poll every 60 s, up to 10 min, then abort the spike — never SIGTERM it). Record the empty writer list + timestamps in the spike log.
5. **Hold the orchestrator flock:** the spike script opens `/tmp/radd-spike-freeze.lock` and holds `fcntl.flock(LOCK_EX)` for the whole freeze. (No daemon flock exists yet; this file is the interim fence marker. The daemon's lock replaces it in G3.)
6. **Record baseline:** DB size, WAL size, page_count + per-table counts (read-only connection), disk free, API p95 baseline sample.

## 3. Checkpoint — verified, not assumed (G2.2 hard abort criterion)

1. Run `PRAGMA wal_checkpoint(TRUNCATE)` from a dedicated connection. **Check the return: `busy` must be 0 AND the `-wal` file size must be 0.** Either failing means the file is not quiescent (API readers hold snapshots) — retry after a 1 s sleep, up to 60 times.
2. **Abort path (demonstrated by the spike, not just described):** before the real checkpoint, the script deliberately holds a read snapshot (open connection + `BEGIN` + a large `SELECT`), runs the checkpoint, and records `busy=1` → abort. Then it releases the snapshot and re-runs to `busy=0`. The log must show a busy case aborting (or a demonstrated drain/fence of readers before a successful checkpoint).
3. **Ordering (Claude final confirmation):** the checkpoint check is tied to the pause — the writer fence (step 2) is in place BEFORE the checkpoint runs, and the file is not streamed after the pause is released. The spike tests this ordering explicitly (fence → checkpoint → stream, pause held throughout). A TRUNCATE returning busy=0 proves the WAL was reset at that moment, not that the file stays quiescent.
4. If the checkpoint never reaches busy=0 / WAL=0: **ABORT the backup** — release the freeze (step 5) and report. Do not stream a non-quiescent file.

## 4. Stream (G2.1 / G2.3)

1. The spike script streams the quiescent `.db` file through `zlib.compressobj()` (gzip framing, level decided by the Leg 1 probe) over stdout, with `os.posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED)` as it reads, at `nice +10`. No local temp copy (zero local copy in the streaming path; ~256 MB segment buffer only in the segmented path).
2. **Transport for this spike:** SSH to the hatch VM (off-box), where a splitter writes ~256 MB compressed segments + a manifest object last (segment list + per-segment sha256 + whole-stream sha256/MD5). A backup counts only when the manifest exists. (The OCI PAR PUT leg is tested separately in Leg 3 against a local server + httpbin; OCI endpoint acceptance is unproven until a real PAR exists — see §6.)
3. **Quiescence monitor:** during the stream, the script samples WAL size + DB size/mtime every 30 s. Any change is logged and flags the stream SUSPECT; the drill arbitrates.
4. **Manifest counts** (page_count + posts/download_sources/cat_links/cat_works/resolved_cache) are taken from the same quiescent snapshot, before streaming starts (G2.3).
5. After the stream: re-verify WAL=0 + DB size/mtime unchanged, then release the freeze immediately (step 5) — do not hold the pause longer than needed.

## 5. Release (in order)

1. Remove `/tmp/fast-probe-sweep.stop`.
2. `sudo systemctl start radd-sweep.service` (verify a fast_probe PID is alive).
3. `sudo systemctl start radd-autocrawl.timer` (verify the next fire time).
4. Release the flock (script exit).
5. Verify the API serves (`/api/v1/posts` 200) and the sweep is running. Record relaunch timestamps.

## 6. Known limits of this spike run (honest)

- **No OCI bucket / PAR exists.** No `oci` CLI, no `~/.oci` config, no API key on the VM or hatch; the OCI metadata endpoint is unreachable (instance principals unavailable). The PAR must be created by console (bucket in ap-mumbai-1 + 90-day PAR) — a parent/user step. Until then: chunked/Content-Length acceptance by OCI is UNPROVEN (client behavior proven in Leg 3 only); the lifecycle rule (G2.5) is specified text, not demonstrated; PAR rotation is untested. The spike proves the mechanism end-to-end over SSH transport + the HTTP client code paths, and the drill proves the backup restores. The hard rule stands: **no backup path available → no migration, no remap, no full projection** — the OCI leg is the remaining item, not the mechanism.
- **The API stays up during the stream** (G2.6 needs live p95). Tap-time `resolved_cache` writes are the one unfenced writer; the quiescence monitor + drill arbitrate. If the drill fails on a torn stream, the spike fails and the next run fences the API (brief stop) instead.
- **Restore drill runs on hatch** (off-box relative to the Oracle VM: 89 GB free, 4 CPU). The on-VM restore procedure is specified separately with RTO ≤ 2h.

## 7. Evidence the spike must produce

- Spike log (`/tmp/g2-spike.log` on the VM + copy on hatch) with every measured number.
- Backup manifest (segments + sha256/MD5 + counts) on hatch.
- Drill log (download + integrity_check + counts exact + resume-writes check) on hatch.
- This runbook (this file) + the disk-budget table (G2.7) + the lifecycle-rule text (G2.5).
