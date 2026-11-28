# Instant-play pool re-run — 29 Nov 2026 (backend-loop item 15)

Branch `loop-item15-pool-rerun` from main `4d1dbd7`. Script + method unchanged
from `~/workspace/play-proof-resume-20261127.md`: existing
`/home/ubuntu/play-proof/reresolve_pool.py`, batches of 25, commit per success,
busy_timeout 60s, 90s per-resolve deadline, 2s delay, load gate 4.0, no
1fichier, live press (REL=90212, POST /api/v2/play → GET /api/v1/stream
no-follow) between batches. No code changed, no test module touched.

## Pre-flight (02:52 PKT 29 Nov, read-only)

- Pool total **1,475**; attempted **1,576**; **unattempted 40**:
  pixeldrain.com 32, hubcloud.mov 3, hubcloud.ist 2, streamtape.com 1,
  vcloud.my 1, pixeldrain.dev 1.
- Load 5.83 (6.18 peak) — above the 4.0 gate, so the pass WAITED. Load fell
  to 3.42 by 02:56 and the first batch started then.
- Autocrawl merge (`merge_fleet.py` PID 1264418) was running at start and
  finished during batch 27. Sweep (`fast_probe.py` PID 1267751) ran
  throughout and was never stopped. No gate backup at any point: no
  `sqlite3 .backup` process, newest gate-backup file mtime 19:13 Nov 28.
- MemAvailable 8,984 MB, SwapFree 3,959 MB — fleet guardrail clear.

## Batches

| Batch | Rows | Resolved | Failed | Gated | Seconds |
|---|---|---|---|---|---|
| 27 | 25 | 23 | 2 | 0 | 266 |
| 28 | 15 | 15 | 0 | 0 | 85 |
| 29 | 1 | 1 | 0 | 0 | 5 |
| **Total** | **41** | **39** | **2** | **0** | **~356** |

- Batch 29 is one row banked mid-pass (regrowth after the 02:52 measure).
- Final re-measure 03:10 PKT: pool total 1,475, attempted **1,617**,
  **unattempted 0** — the pool is clear. It will regrow as prefetch banks
  new rows; that is the sweep/prefetch cycle's normal operation.

## The 2 failures

| link_id | Host | Error |
|---|---|---|
| 10118843 | hubcloud.ist | OperationalError: database is locked (91.8s) |
| 7246351 | vcloud.my | no_playable_source (5.14s) |

The DB-lock hit batch 27's first resolve while `merge_fleet.py` was still
running; the script's `[init_db]` retry recovered and the batch finished
23/25. Failed rows bank nothing and delete nothing, per the script's rule.

## Resolved but NOT banked — 9 pixeldrain rows (follow-up owed)

9 of the 39 "resolved" rows were `stored: false`: the pixeldrain resolver
returns the API URL (`https://pixeldrain.com/api/file/<id>`), which
`record_resolved_cache` refuses as a non-media URL (selfheal-B2 hook).
Batch 27: links 8679197, 10143349, 10145079, 10143314, 10145003.
Batch 28: links 10118841, 10118876, 10118846, 10118871.
So truly banked this session: **30 rows**; 9 links prove resolvable but do
not become instant-play. Follow-up: the pixeldrain resolver should return
the media URL (or the banker should accept the API URL after a media
probe). (Not the dead `pixeldrain.dev/u/negn6f` static id from 23 Nov —
these `pixeldrain.com` rows resolve fine.)

## Live press checks (REL=90212, all 302 = plays)

- 02:56 — urllib `press_check.py`: play 200, stream GET timed out at 30s.
  Slow under load, not a failure: the curl re-check 3 min later returned
  302 in 21.07s.
- 02:59 — curl: play 200 in 0.07s, stream **302 in 21.07s** (merge + sweep
  load still on).
- 03:03 — curl: play 200 in 0.013s, stream **302 in 0.014s**.
- 03:07 — curl: play 200 in 0.013s, stream **302 in 0.022s**.
- 03:10 — curl: play 200 in 0.017s, stream **302 in 1.34s**.
- Service stayed healthy; final counts posts 461,654 /
  download_sources 4,782,947 (unchanged from 02:48); disk 34G free;
  load 0.57 at end.

## Operator note — partial kill, batch NOT restarted

After the 02:56 urllib press timeout I tried to stop batch 27, but `kill`
took only the wrapper PID 1271833; the python child (PID 1271834)
survived and completed the batch. The batch was deliberately NOT
restarted: the state file shows 1,601 attempted after batch 27
(1,576 + 25, exactly once), so no row was attempted twice.

## Files (Oracle VM)

- State: `/tmp/playproof-reresolve-state.json` (1,617 attempted)
- Log: `/tmp/playproof-reresolve.log` (JSONL, `done` lines per batch)
- Batch outputs: `/tmp/playproof-batch27.out`,
  `/tmp/playproof-batch28.out`, `/tmp/playproof-batch29.out`
