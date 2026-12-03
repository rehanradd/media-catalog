# CONTINUITY.md rotation — stream-nonmedia-1-16 (2026-12-04)

The oldest session entry, moved verbatim out of `Fast_Fetch/CONTINUITY.md` while logging the stream-nonmedia-1-16 fix, to bring the index back under its 12,000-byte budget.

## 2026-12-03 - Press-rank-1-19 (backend-press-rank-1-19, unlanded)
- Press ranked dead/expired copies ahead of a valid banked copy: the app plays `stream_candidates` in order, never re-ranks, but `_sort_links` knew only the projected state — Doraemon 1080p pressed dead pixeldrain (cat 7977 / ledger 8012663, stale `active`) first, the valid dl copy (cat 7974 / ledger 8012660, banked to 20:22 PKT) only via the tier winner, 63 s after the press, past the 50 s watchdog.
- Fix in `catalog_api.play_bundle` (option b): new `_stream_live_rank`: 0 servable banked (`lookup_cache`), 2 known-dead (fresh failure at the current resolver version, no servable bank), 1 cold/unchecked (fail-open). `stream_candidates` re-orders by (live rank, `_sort_links` place); a rank-0 resolve copy joins the streamable set. Dead links stay in `candidates`. 409 logic, 12 h TTL untouched.
- Live check, new code: `stream_candidates` [7974, 7977, 7975], `recommended_link_id` 7974 (was 7977); ranks 8012663→2, 8012661→2, 8012660→0, 8012667→2.
- Tests: 7 new in `PressRankLiveEvidenceTests` + `drive_page` builder. Local OK: catalog_api 208, bundle_handles 8, tiers 69, resolved_cache 134, api_v2 132 (one transient failure, green on re-runs), docs_invariants 22.
- Backend CI pending on the exact tip. Do NOT merge - parent gates.
