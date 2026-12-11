# 2026-12-11 — Blitz assign priority: prove zero-working titles first

Owner order 21:02 PKT: perfection, full speed; every title must
play + download; do not waste time stuck.

`pick_frankfurt_candidates` no longer tiers by warmer popularity.
New tiers from a cached (600 s) per-work aggregate over
`idx_cat_links_work` (index-only GROUP BY; assign itself only seeks
top slices by work_id, cheap on 1-CPU Mumbai):
1. zero verified-active links, most releases first (top 4,000)
2. new titles (first_seen_at within 14 d) still unproven (1,000)
3. plays but no verified download path (1,000)
4. aging verified-active recheck (new index
   `idx_cat_links_state_evidence(state, last_evidence_at)`)
5. long tail, oldest evidence first

Dead/expired links are never assigned: an all-dead work is parked
until re-sourced. Inside a work: rank_score desc, latency asc.
Batch selection is one link per (work, host) first, second pass
fills. Leases, cap 150, adult/kind/host filters, 429/503 unchanged.
Tests: test_device_probes 58 OK (4 new priority tests),
test_api_v2.V2FrankfurtTests 7 OK. Branch `fix/blitz-assign-priority`.
Not merged/deployed — parent after poster repair.

Fix 2026-12-12 (deploy proof): `cat_works.first_seen_at` is TEXT
'YYYY-MM-DD HH:MM:SS' in both production catalogs, not epoch REAL
as the fixture had it — first live assign crashed TypeError
(str >= float) in `_frankfurt_priority`. SQL now converts text to
epoch via strftime, numeric passes through; fixture stores TEXT
like production. test_device_probes 58 OK.
