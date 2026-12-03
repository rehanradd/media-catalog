# CONTINUITY.md rotation — press-rank-1-19 (2026-12-03)

The oldest session entry, moved verbatim out of `Fast_Fetch/CONTINUITY.md` while logging the press-rank-1-19 fix, to bring the index back under its 12,000-byte budget.

## 2026-12-03 - Press-honest-409 (backend-press-honest-409, unlanded)
- /api/v2/play now 409s (no_playable_source) when every playable tier's copies carry a fresh negative-cache failure and no servable banked row exists to fail open to — the Doraemon post 38280 shape (press returned 200 with dead HubCloud tiers; the player then got 45x stream 404 all_siblings_negative_cached). The 409 names the tried tier links (link_id + state + reason all_siblings_negative_cached) + candidate_count, matching the existing 409 format.
- New helpers _press_has_live_tier / _negative_cached_tried in api_v2.py, reusing the Session 113 walk law (_release_has_unfailed_candidate) + the fail-open banked check (_release_has_servable_banked_candidate). Fail-open: cold titles, uncheckable tiers and read errors still answer 200. TTL untouched (12 h). Gated/download-only answers untouched (the gate fires only on a 200 that would carry playable tiers).
- Tests: V2PlayCacheAwareFallbackTests (e) now expects the 409 (was: named bundle stands with 200); new (g) work_id all-failed -> 409. The 200-preservation cases (one unfailed copy, stale version, expired failure, live sibling) still pass.
- Local OK: api_v2 132, database OK (skipped=1).
- Backend CI pending on the exact tip. Do NOT merge - parent gates.
