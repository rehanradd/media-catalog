# Prepare Phase 3 — per-slot pipeline, no per-candidate bound (2026-12-08)

## What failed (parent scratch proof, 02:15–02:17 PKT 8 Dec, tip e1d550f0)

- Inception work 11416: `{"ok": true, "release_id": 2094683, "qualities": []}` — still 0.
- FD work 9921: `{"ok": true, "release_id": 2094644, "qualities": [720p, 480p]}` — only 2, **1080p missing** (regression vs live FD's 3 qualities).
- Do not merge the branch until the proof bar holds.

## Diagnosis (Phase 3 subagent, run 02:24 PKT, pid 1834386, `/tmp/diag_phase3.py`)

- FD 1080p best hubcloud ledger 12101301 succeeds in 5.1 s; its fallback kmhd fails in 0.6 s. FD 1080p depends on the best print completing — its resolve time is ~5–10 s, right at the 8 s bound: a race. Cutting the best print loses 1080p outright.
- Inception 1080p uploadflix ledger 12101358 fails in 32.3 s; hubcloud fails 1.8 s (`bridge_unresolved`); themoviebox ledger 12101443 **succeeds in 4.4 s**. 480p: uploadflix fails 39.0 s; themoviebox succeeds 4.7 s; googleusercontent succeeds 3.7 s. 720p has no live tier link. Realistic Inception: 1080p + 480p = 2 qualities.
- Root cause: the resolver does **not** honour the per-candidate deadline for uploadflix (31.1 s despite an 8 s deadline, proved in `/tmp/diag_deadline.out` 01:14 PKT; the Phase 2 lane's claim that the resolver caps its own fetches is false for this host). The hung jobs occupy all 3 pool workers for 30+ s, so fallback jobs queued behind them never start. The round-wait bound only abandons the future from the route's perspective; it does not free the worker. The 8 s bound is both ineffective (uploadflix) and harmful (cuts FD's slow live print).

## Fix (Phase 3, branch `fix/prepare-fallback-next-print`)

- **Per-slot pipeline** replacing the lockstep round loop in `_prepare_quality_slots`'s live-resolve phase (`Fast_Fetch/api_v2.py`, Phase 2 block). Each quality slot is an independent chain; a slot's next candidate starts as soon as a worker is free, never waiting for another slot's slow candidate.
- **No per-candidate bound**: `_PREPARE_PER_CANDIDATE_SECONDS` (8.0) removed. Each job carries the whole remaining call deadline. The fallback gets its turn by running concurrently on another host, not by cutting the best print off.
- **Host-concurrency as a preference, not a hard rule** (`_pipeline_take`): at most one resolve per host at a time, *unless* a slot has no other choice — a slot whose only remaining copy is on a busy host still presses it (Gated Twins, 2026-12-06: its 1080p and 720p copies share one host, and the slow 1080p must not hide the fast 720p). A busy-host fallback is only taken when the slot has no in-flight candidate on that host already (no redundant second copy of the same hung host for the same slot).
- **Hedging refill**: the refill repeats until a full round submits nothing, so a slot's fallback on another host is pressed in the same round as its best, not after the best finishes. Round-robin across slots preserves fairness (one candidate per slot per round). Each submission spends a worker or a resolve, so the repeat terminates.
- **Early exit**: when every slot is verified, the route returns at once instead of waiting out the hedges that lost (a hung best print still unwrapping on its own thread).
- Kept: the 15 s call deadline, the 6 live-resolve cap, 3 workers, host-skip (host-level failure skips the host for the call; file-level 404 does not), the PL-14 rate-limit retry, tier-links-first + cap reservation for deferred tiers, negative-cache rules.

## Tests (`Fast_Fetch/test_api_v2.py`, 164 tests, all green)

- Replaced `test_work_id_slow_candidate_is_abandoned_for_the_fallback` (patched the removed bound) with two Phase 3 tests on a new `_hedge_twins` fixture (best on gdtot, fallback on googleusercontent — different hosts):
  - `test_work_id_slow_best_is_hedged_by_fallback_on_another_host` — hung best (3 s then fail) + live fallback: quality lists from the fallback, elapsed < 2.5 s (returns without waiting out the hung best).
  - `test_work_id_slow_but_live_best_is_not_cut_for_the_fallback` — slow-but-live best (3 s then success) + dead fallback: quality lists from the best (stream_id names the best ledger), elapsed >= 2.5 s (the slow live best is given its time). This is the FD 1080p regression test — it fails on the Phase 2 bound.
- The Gated Twins test (`test_slow_first_slot_does_not_starve_later_slots`) failed on the first Phase 3 build (host-concurrency starved the 720p copy sharing the host) and now passes via the busy-host fallback.
- Also green: `test_resolver_probes.py` (22), `test_current_hosts.py` (92), `test_download_endpoint.py` (32).

## Still to do

- Scratch proof on the VM (FD = 3 qualities, Inception >= 1, correct filenames) on the final tip, then Backend + Android CI green on the exact tip. Do NOT merge, publish an APK, or restart the live API — the parent decides merge/publish.
