# frankfurt-checker (Rust)

Full port of `frankfurt_checker.py` v2 + `link_health.probe/probe_many`
semantics. Shadow-ready only — Python lane stays authoritative until the
parity gate passes after v4. Python file is the backup; never delete it.

## Build (Frankfurt)
```
cd ~/rust-checker && ~/.cargo/bin/cargo build --release
~/.cargo/bin/cargo test --release
```

## Run (one lane, established env form — token never printed)
```
cd /home/ubuntu/blitzN && set -a; . ./frankfurt.env; set +a
~/rust-checker/target/release/frankfurt-checker --blitz-dir /home/ubuntu/blitzN
```
Flags mirror Python: `--once --self-test --blitz-dir --api-base
--prefetch-limit 150 --low-water 50 --work-batch 50 --stale-after 750`.
Extra: `--shadow` (probe+journal, never outbox), `--probe-urls FILE`
(offline parity/benchmark JSON).

## Shadow-mode runbook (after v4 unlocks assign pool)
1. Run Rust lane in its OWN dir with `--shadow` on real assignments;
   Python lanes remain authoritative, reporter drains Python outboxes only.
2. Compare journal verdicts (ok/http_status/protocol/error) Rust vs Python
   on same link_ids; gate: >=99% agreement over >=10k real checks.
3. Switch ONE lane to Rust (no --shadow), verify checkpoint freshness +
   outbox drain + fold counts for 1h.
4. Roll lane-by-lane. Rollback any lane: stop Rust, restart Python lane
   from its own dir (established form); journal/outbox/checkpoint formats
   are compatible, no data loss.

## Parity evidence (12 Dec 2026)
- Unit tests 4/4 (skip rules, classify, SSRF/host-key, checkpoint).
- Local stub parity vs Python link_health.probe: 8/8 exact (mp4 206,
  m3u8, html, 404, redirect, loop, empty_body, not_media).
- Public 60-URL set: 59/60 (1 diff = live Wikipedia 429 timing).
- Fixture assign: journal+outbox+checkpoint correct; 1fichier
  datacenter_blocked, vidbolt warp_required, shadow writes no outbox.
- Benchmark public set (timeout-bound): Rust 19.04s vs Python 19.48s wall,
  RSS 15.7MB vs 37.4MB (2.4x less). Pilot engine-only: 2.5x faster.
