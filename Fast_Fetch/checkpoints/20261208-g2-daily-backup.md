# 2026-12-08 — G2 daily-backup tools landed (fix/g2-daily-backup-tools)

**Branch:** `fix/g2-daily-backup-tools`. **Base:** main `3c3fb39a`.
**Status:** landed in the repo (code + tests + driver + runbook); the daily
schedule cutover to the G2 path is a separate operational step (see §5).

## 1. What landed (Fast_Fetch/)

The G2 backup suite, proven by the Dec 5–6 spike (freeze 19.4 min, drill
PASS on animepeak0, 22.0 min, integrity "ok", counts exact, tamper rejected),
now lives in the repo instead of only in `~/workspace/g2-spike/`:

| File | Role | Source |
|---|---|---|
| `g2_spike.py` | VM-side: freeze (stop sweep + autocrawl, wait writers, flock) + WAL TRUNCATE checkpoint + gzip stream to stdout, with a MANIFEST line on stderr. Also `probe-compress` and `abort-demo`. | `g2-spike.py` (byte-identical logic; docstring paths updated to the repo) |
| `g2_split.py` | Off-box splitter: stdin gzip stream → 256 MiB segments + `manifest.json` written LAST, only on clean gzip EOF. No manifest == not a backup. | `g2-split.py` (byte-identical logic; docstring paths updated) |
| `g2_drill.py` | Off-box restore drill: manifest verify (per-segment + whole-stream sha256/MD5 + VM cross-check) → decompress to `restored.db` → `integrity_check` → counts vs manifest → spot checks → middle-segment rejection test. | `g2-drill.py` (byte-identical logic; docstring paths updated) |
| `g2_p95.py` | p95 sampler (VM): samples `/api/v1/posts` + `/api/v2/works/159655` every 2 s during a backup. | `g2-p95.py` (byte-identical) |
| `g2_http_leg.py` | HTTP PUT leg tests: chunked + Content-Length + segmented PUT against a local recorder + httpbin (proves the upload client paths; OCI acceptance still unproven — no bucket/PAR). | `g2-http-leg.py` (byte-identical) |
| `g2_daily_backup.py` | **NEW driver (the wiring):** runs the daily G2 pipeline from hatch — SSH freeze-stream on the VM → split locally → manifest cross-check → optional `--drill` (scp to animepeak0 + drill). `--dry-run` proves the whole pipeline on a synthetic stream (no SSH, no live DB, no sweep stop). Real mode refuses when VM free disk < 15 GiB, a `backup_manager.py` is already running, or `/tmp/fast-probe-sweep.stop` exists (another gate owns the sweep). | new |
| `g2_runbook_manual_freeze.md` | G2.2 manual-freeze runbook (freeze order, checkpoint abort criterion, stream, release, known limits). | `g2-runbook-manual-freeze.md` (verbatim) |

Renames are `g2-spike.py` → `g2_spike.py` etc. (snake_case, matching
`backup_manager.py` / `run_backup.py`). No logic changed in the five tools.

## 2. Tests (Fast_Fetch/test_backup_manager.py, already in Backend CI)

New `TestG2Backup` class (5 tests, offline, stdlib-only, temp-file based;
G2 modules imported lazily inside each test so a G2 import problem cannot
break the existing backup_manager suites):

- `test_g2_split_segments_and_manifest` — synthetic gzip stream → 1 segment
  + manifest; whole sha256/MD5, per-segment sha256/size, `gzip_eof` all exact.
- `test_g2_split_incomplete_stream_rejected` — truncated stream → exit 3,
  `INCOMPLETE.txt`, no `manifest.json`.
- `test_g2_drill_verify_decompress_counts_and_reject` — synthetic DB →
  split → drill (full path, integrity_check on the tiny DB) → `drill PASS`,
  `restored.db` byte-identical; `verify_segments` refuses a flipped segment.
- `test_g2_spike_probe_compress` — `probe-compress` on a temp file → exit 0,
  logs ratio + sha256.
- `test_g2_daily_backup_dry_run` — driver `--dry-run` → exit 0, `dry-run PASS`,
  manifest exists.

The live `freeze-stream` path is NOT run in CI or in the dry-run (it stops
the sweep and streams the production DB). It is proven by the Dec 6 spike
evidence, not re-run here.

## 3. Why this is the daily-backup tooling (and what it replaces)

The current nightly (`radd-backup-hf.service`, 03:40 PKT) takes ~5 h
(2h46m slim refresh + ~90m tar + upload) and once timed out at 4 h (fixed to
8 h); the manager never `gzip -t`s the archive before uploading. The G2
path streams the quiescent DB in ~19 min with 0 MB local disk (stream to
stdout), writes a manifest-verified segmented backup, and the drill proves
it restores. The driver (`g2_daily_backup.py`) is the single entry point the
daily schedule calls.

## 4. What is NOT done here (separate steps, flagged not hidden)

- **Daily schedule cutover:** the systemd timer still runs the old
  `backup_manager.py` flow. Switching the timer to the G2 driver is a VM
  operational change — do it only after the running backup finishes and
  disk is clear (disk was 15G, the floor, at 05:14 PKT 8 Dec with
  `backup_manager.py` pid 1858197 still running). Do NOT run a real G2
  backup while that backup or the twin-fold gate is active.
- **OCI PAR PUT acceptance:** still unproven (no bucket/PAR); the lifecycle
  rule (G2.5) is specified text, not demonstrated. The Dec 6 tarball restore
  drill is still owed (the G2 drill covers the segmented format, not the
  tarball).
- **No backup or keeper was deleted.** The 0249 orphan keeper and the 2127
  dedup-fold gate backup are untouched. No merged-catalog data, live DB,
  farm, sweep, or fold-lane state was touched.

## 5. Verification (local, before CI)

- `python3 -S Fast_Fetch/test_backup_manager.py` — all tests pass
  (existing + 5 new G2 tests).
- `python3 -S Fast_Fetch/test_docs_invariants.py` — 22/22 pass (count claim
  updated 332→333 / 329→330 dated for this checkpoint file).
- Driver `--dry-run` — `dry-run PASS` (synthetic DB → split → manifest
  cross-check → drill).
- Each tool dry-run individually (probe-compress, split, drill) — see the
  landing report for the exact commands + outputs.

## 6. Gate

Backend CI + Android CI green on the exact tip, compare fast-forward, no
`google-services.json`, no conflict markers, merge by ref update. The live
tree is NOT fast-forwarded by this landing (code only; the VM gets the tools
on the next deploy that touches Fast_Fetch/).
