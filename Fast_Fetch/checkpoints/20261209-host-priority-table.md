# Host-priority table — AirFlix §3, serving-order tie-breaker (2026-12-09)

Branch `fix/host-priority-table`, from main `a9cc5fe9`. Item 1 of the
AirFlix build (`~/workspace/airflix-build-20261209/IMPLEMENTATION-PLAN.md`).
Own code written from the technique descriptions — no AirFlix/KiduyuTV
code copied, no hardcoded cookies/keys.

## What it is

`Fast_Fetch/api_v2.py`: `_HOST_PRIORITY_RANK` (play + download tables),
`_host_priority_bucket(host)`, `host_priority_rank(host, job="play")`.
The table ranks the FINAL host (a resolved copy's `final_url`, else its
`source_url`) — where the file sits, not the bridge that led to it.
Buckets: cloud (public/presigned R2), worker (`*.workers.dev`), direct_ip
(bare IPv4 — the vsembed pool), gofile, hls (Vidmoly `*.vmpx.online`,
tlnob `*.tlnob.com`), pixeldrain, streamtape, fastdl, hubcdn, megaup,
gdrive (Google user-content), unknown. Play: cloud < worker < direct_ip <
gofile < hls < pixeldrain < streamtape < fastdl < hubcdn < megaup <
unknown < gdrive. Download: cloud < gdrive < pixeldrain < direct_ip <
megaup < gofile < streamtape < fastdl < hubcdn < hls < worker < unknown.
Both AirFlix orderings are preserved as subsequences; unknown sits
between the known mid-tier and the known-worst for the job, so a new
good host is never demoted below a host known to be wrong for the job.

## Where it applies (and where it does not)

`_print_host_ranks` now returns `(ranks, priorities)` and `_band_order`
takes `job="play"|"download"`; the sort key is
`(band_rank, -host_rank, priority, -quality_score, id)`. The table is a
tie-breaker AFTER the measured host rank and BEFORE the score — it never
changes `tiers.score` (design doc §7.3: the score formula does not
change), and the verified/banked preference in `_play_first_playable`
still dominates. Play callers use the default; both
`_prepare_candidate_prints` branches pass `job="download"`.
Deliberate scope: the §7.3 link-level 50-point latency window is NOT
implemented here — `_sort_links` already orders by exact rank_score then
latency, and bucketing that is a bigger change reserved for the
link-priority engine's §7.3 work.

## The hedge-test interaction (why a fixture changed)

The download table reordered the prepare candidates: in `_hedge_twins`
the fallback (googleusercontent, rank 2 for download) outranked the best
(gdtot, unknown), so the hung best was never pressed and
`test_work_id_slow_best_is_hedged_by_fallback_on_another_host` failed
(1 tried, expected 2). The hedge mechanism itself is host-agnostic, so
the fixture was swapped, not the mechanism: best is now on
googleusercontent, fallback on gdtot — best-first by both score and the
download table, and both hedge tests pass unchanged in assertions.
`_fallback_twins` (both prints on googleusercontent) was unaffected.

## Tests (all green locally, 2026-12-09)

- `test_host_ranking.py`: 32 tests OK (24 before + 8 new:
  `HostPriorityClassifierTests` ×4, `BandOrderHostPriorityTests` ×4 —
  classifier per bucket for both jobs, bad-job fail-open, priority
  breaking a host-rank tie for play, the download reversal, measured
  rank still beating priority, final-URL host beating the bridge host).
  The 8 new tests FAIL on main (2 failures + 5 errors without the
  `api_v2.py` change) — they are not vacuous.
- `test_api_v2.py`: 188 tests OK (after the fixture swap; 1 failure
  before it — the hedge test above).
- `test_tiers.py`: 69 OK. `test_serve_verify.py`: OK.
