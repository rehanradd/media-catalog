# Device-probe server build — session note (2026-12-08)

Branch `fix/device-probe-server` (base main `e6b82e8c`). Design:
`~/workspace/device-probe-ranking-design-20261208.md` (§§2, 10, 11).
Server side only, code only — touches neither the merged catalog nor the
live DB, no merge, no publish, no live restart. Parent decides the merge.

## What was built

- `POST /api/v2/probes/report` — batch report, ≤100 results/batch, ≤1
  batch/5 min/device, ≤100 results/device/day; 429 + `Retry-After` on
  excess, excess never stored. Auth: per-install UUID in
  `X-Device-Token`, server stores only its SHA-256 hash. Results carry
  only `ProbeResult` fields; free-text `error` is dropped, stable codes
  kept. A report for a handle the device does not hold (or a re-issued
  handle for the same link) is dropped as `not_assigned`.
- `GET /api/v2/probes/assign` — returns ≤10 (max 50) leased links,
  ordered by the assign policy (default `hot_first`), lease 900 s.
  `probe_enabled` false → `[]` and no lease/no ops touch. Atomic under
  SQLite's write lock: no two devices ever hold the same link.
- New `Fast_Fetch/device_probes.py` — pure logic: token hashing
  (UUID → SHA-256, non-UUID → None), config clamps, result
  normalisation, the assignment queue, the two-token quorum.
- New ops tables (`ops_db.ensure_ops_schema`): `probe_assignments`
  (lease_id, stream_id, **link_id**, device_token_hash, acquired_at,
  expires_at, status) and `device_probe_reports` (one row per result,
  `folded` 0 pending / 1 folded / 2 held). The `link_id` column is a
  deliberate deviation from the design's sketch: a handle is minted per
  call, so "is this link held right now?" cannot be answered from the
  handle string alone. Rate limits are counts from the ops journal, not
  the design's in-memory token bucket, so the same caps survive a
  process restart and hold across processes.
- Daemon job `apply_device_probes` (P2, `radd_scheduler.py`): folds
  device rows through the sweep's own `catalog_v2.apply_evidence()`.
  State flips only on the existing `corroborated_dead()` rule; a
  failure run must come from ≥2 distinct device tokens unless the
  sweep corroborates. One lone failure can demote the score but never
  flips a state and never makes `/play` skip the link (negative cache
  only on flip). No-verdict samples (blocked/blocklisted/invalid_url)
  are marked folded, never journalled. Bounded, idempotent, never
  dead-letters. Ops marking happens in a second ops write AFTER the
  ledger transaction (never nested — lock-order guard); failures call
  `record_probe_failure()`, successes call `_record_host_health()` —
  never both for one outcome.
- Admin panel (`admin_panel.py`): 7 prober keys in `MONETIZATION_FIELDS`
  (flag `probe_enabled` 1; enums `probe_frequency` daily,
  `probe_assign_policy` hot_first; ints batch 10 / daily cap 100 /
  min recheck 86400 s; text target ""), new `_ENUM` kind with refusal
  of out-of-set values, and a flat additive `"probe"` block in
  `remote_config()`. Daily cap 0 stays 0 ("no probing"), never the
  default. `hot_first` currently orders by work link-count — the
  catalog keeps no opens/trending table yet (documented in the code).
- AdminV2 (`live_stores.py`): prober keys are **v1-only** (22 → 29,
  total 45 → 52), same explicit decision as ad cadence/coin/streak
  knobs — no v2 writer touches them; the v1 card is the write path.
  `_LIVE_COLUMN_DEFAULTS` + `_REMOTE_CONFIG_INT_FIELDS` updated;
  `test_publish_redesign.py::test_45_fields_partition` updated
  (45 → 52, 22 → 29).

## Deliberate scope notes (follow-ups, not this build)

- Trust weighting + quarantine automation and the host anomaly flag
  (design §4/§11.5 items 1–3) are NOT implemented — quorum (≥2
  tokens) + assignment-only + caps are the implemented anti-poisoning
  layers.
- Nginx does NOT allow-list `/api/v2/probes/*` on the public port
  (same posture as every other v2 route). Exposing probes publicly is
  a separate, parent-owned decision.
- A v2-panel publish path for the prober keys is a follow-up.

## Tests (all green, run locally before push)

- `test_device_probes.py` (new, 28 tests) — token hashing, config
  clamps, normalisation, quorum, queue ordering/filters. CI step added
  to `backend-ci.yml` after `test_api_v2.py` (CI enumerates test files
  explicitly; a new file needs its own step).
- `test_api_v2.py` — 164 tests incl. 8 new `V2DeviceProbeTests`
  (assign leases + disjoint slices, report folds into rank, bad token
  400, not-assigned drop, 5-min 429, >100 results 400, probe off → [],
  single-device 404 held, two-device 404 on different days → dead).
  One bug found and fixed during that run: `token_sets` stored a tuple
  then assigned to it (`TypeError: 'tuple' object does not support item
  assignment`) — fixed by storing a list.
- `test_radd_scheduler.py` — 32 tests incl. 5 new `DeviceProbeFoldTests`.
- `test_admin_panel.py` — 123 tests incl. 3 new probe tests (defaults,
  saved knob reaches the phone, bad enum/int refused not stored).
- `AdminV2/tests/test_publish_redesign.py` — 34 tests; plus
  `test_publish_flow.py` (32), `test_host_registry.py` (27),
  `test_unit.py` (60) — all OK.
- Scratch proof `/tmp/device_probe_scratch.py` (throwaway, drives the
  real wire paths on a throwaway projected catalog): assign A 10 links
  lease 900 s; assign B 2 links, overlap 0; report 1 success accepted;
  fold ran, row folded=1, link 3 rank 100 → 820, state unchecked →
  active, `last_evidence_at` stamped; probe_enabled=0 → `[]`.
  `SCRATCH PROOF OK`.

## Gate (owed at next step)

Commit on `fix/device-probe-server` (author rehanradd, never Gmail),
push from HATCH, dispatch Backend (398476976) + Android (398476977)
CI by numeric workflow ID, verify both green on the exact tip.
Do NOT merge/publish/restart — parent decides.
