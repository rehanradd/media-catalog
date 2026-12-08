# 2026-12-08 — Stop the API submitting `bank_final_url` jobs to the dead spool

Branch: `fix/stop-bank-final-url-spool` (from main `3c3fb39a`).
Task: follow-up from the scheduler stop — `radd_scheduler.py` was stopped
(pid 965189 killed 05:31 PKT 8 Dec) because it was the only writer of
`launch-v2.db` and nothing reads that DB for serving. The API still
submitted `bank_final_url` jobs to the now-dead spool (~19/hour; P1
rejected at 900 pending, spool max 1,000 in ~2 days).

## What the code did

`_bank_hubcloud_siblings` (fast_fetch.py) banked one gamerxyt page's links
onto every sibling row in two halves (G3 plan §3.1): the CACHE half
(`resolved_cache` in the ops file, synchronous via `_record_sibling_cache`)
and the LEDGER half (`UPDATE download_sources SET final_url ...`) as a
`bank_final_url` spool job for the daemon. The scheduler lane verified the
cache half is what makes the next press warm and runs synchronously in the
API, so stopping the submit does not break prepare/play.

## The change (fast_fetch.py only — no other submitter exists)

- Deleted `_submit_bank_final_url` (its only caller is gone). The only
  `bank_final_url` submitter in the tree was this function, called only
  from `_bank_hubcloud_siblings`.
- `_bank_hubcloud_siblings` now banks cache + expiry only: the spool
  submit loop is gone (`banked = list(...)` straight from the read), the
  docstring says the ledger half is gone and why (daemon stopped
  2026-12-08; a job would only pile up in a spool no daemon drains).
- `_record_sibling_cache` docstring updated the same way (the cache row
  is now the whole bank).
- `_spool_dir_for_conn` kept: `api_v2.py` still uses it for the four
  other job types (`apply_device_probes`, `record_evidence`,
  `apply_metadata_fill`, `record_offset`).
- `radd_scheduler.py` untouched: its `_handle_bank_final_url` handler
  stays (dead-but-tested code; a revived daemon could still apply such
  jobs). The other four api_v2 submitters are also untouched — they pile
  up the same way, but stopping them is a separate product decision,
  not this task's scope.

## Tests updated to the new contract

- `test_press_bank_busy.py` (`test_siblings_bank_after_lock_release`):
  asserts `banked == 2`, 0 spool jobs (`list_pending == []`), ledger rows
  never updated, pressed + non-sibling rows untouched. The daemon-drain
  section is gone.
- `test_hubcloud_oneround.py`: deleted the `_drain_spool` helper (all
  four callers updated). Sibling ledger rows now keep their seeded
  `final_url` / `status`; the cache row still carries the fresh URL
  (source `jit`, `fail_count` 0); the expiry half still runs inline, so
  the fsl_r2 sibling's `expires_at` is still the fresh signed window.
  The refusal test still asserts no cache row on a non-media sibling.

## Tests run locally (all green, this branch)

- `test_press_bank_busy.py`: 7 tests OK.
- `test_hubcloud_oneround.py`: 20 tests OK.
- `test_api_v2.py`: 172 tests OK.
- `test_radd_scheduler.py`: 32 tests OK (untouched, no regression).
- `test_per_segment_retry.py`: 13 tests OK (its `_drain_spool` drains
  evidence jobs, not `bank_final_url` — unaffected).

## Live state measured before the change

- Spool `/home/ubuntu/radd-stream-data/spool`: 0 pending jobs at
  ~05:40 PKT (daemon drained everything before it was killed; the
  pile-up had not started yet). Heartbeat: pid 965189, 821 jobs
  completed, last completed `bank_final_url` link 466727.
- `submit_job` dedupe is (job_type, target_id), so the pile-up is one
  file per distinct link id, not per press.

## Still to do (parent / deploy)

- Push branch, Backend + Android CI green on the exact tip, merge by
  ref update, restart the API by exact PID (`ss -tlnp | grep 8080`),
  then live proof: FD + Inception prepare return qualities AND the
  spool stays at 0 pending jobs after presses that bank siblings.
- Do NOT delete `launch-v2.db` (frozen 5.0 GB file — separate decision).
- Do NOT change the quality gate.
