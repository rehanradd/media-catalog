# 2026-12-13 — Frankfurt assign 503 lane deaths: root fix

Twelve Rust lanes share one token/IP and one ops flock. Measured
2026-12-12 ~23:44-00:10 PKT: lanes 1/4/7/9/10/12 exited in waves on
`assign: HTTP 503 persisted` after 12 attempts; nginx assign+report
mix per minute ~2-3x200 / 2-7x429 / 2-4x503. Fold was healthy
(5-min timer, 850-1,600 folded, ~10 s CPU, success) — not the cause.

Root causes, all three:
1. Assign held the ops flock across the whole candidate-pool pick
   (5,000-row scan + priority aggregate), while every other writer
   waits only `OPS_LOCK_API_TIMEOUT_MS` = 250 ms — any overlap 503s.
2. 503/429 retry waits were deterministic (2^attempt capped 60 s;
   fixed Retry-After), so lanes re-collided in the same second.
3. The Rust checker exited the process on transient assign failure,
   moving the collision to the restart burst.

Fix: pool picked before the flock (lease exclusion still inside the
transaction; same-pool double-issue test), priority rebuild
single-flight, Frankfurt assign/report flock budget 20 s
(`OPS_LOCK_FRANKFURT_TIMEOUT_MS`, tap paths keep 250 ms), checker
jitter on 429 (+0-30 s) and 5xx (+0-base), transient assign failure
waits 30-90 s jittered and retries instead of exiting (auth still
fatal, empty queue still clean exit).

Tests: test_device_probes 59 OK (1 new), cargo test --release 6/6
Frankfurt (1 new jitter_bounds). Branch
`fix/rust-checker-assign-jitter-20261213`.

Follow-up same night: lanes 1+7 then exited on a transient
empty-queue assign (pool momentarily all leased/unfolded; both
fetched 150 within seconds of restart). Checker now tolerates 8
consecutive empty refills (45-90 s jittered waits, ~8-12 min)
before the clean empty-queue exit. Server proof after deploy:
assign/report zero 503s from 00:39 PKT, only occasional report
429 (1 batch/s/token guard), fold 1,200-1,500 per 5 min.
