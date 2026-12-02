# CONTINUITY.md rotation — stream-404 fix (2026-12-02)

The two oldest session entries, moved verbatim out of `Fast_Fetch/CONTINUITY.md` while logging the stream-404 fix, to bring the index back under its 12,000-byte budget.

## 2026-12-02 - Verdict-state fix (backend-verdict-state-fix, unlanded)
- verdict_state/classify: http_status 0 + no protocol + unrecognised error is now no-verdict, not dead (One Piece E92 link 75595 killed by one "Playback did not start" report). Stable codes keep verdicts. Stage-2 UA verified correct - no change.
- Backend CI 46872931466 on 169417c2 FAILED on one test: test_admin_panel TheOneWrite re-fold pinned a bare ok=0 row to dead. That shape is a client report with empty detail (record_link_report stores detail or NULL), so the fixture now carries a measured http_404 and a new companion test pins bare-row re-fold to no state (latency still moves). test_admin_panel 120 OK locally; tail 104/104 OK locally (offline-job tail from test_admin_panel onward); fresh CI pending.

## 2026-12-02 - Legacy-id identity fallback (backend-legacy-id-fallback, unlanded)
- translate_legacy_release_id: when the mapped target has zero playable links (SQL spelling of _link_playable) and the as-given id is a real cat release, fall back to identity. Live: 2146 -> Stranger Things 5153 (0 links) while cat 2146 is Doraemon; 22928 -> Arthur Christmas 47703 (2 dead) while cat 22928 is One Piece S4 E92. Verdict-state fix exonerated; app already passes legacyReleaseId=false for cat works.
- 3 new regression tests in test_catalog_api.LegacyReleaseTranslationTests (linkless, dead-only, genuine legacy). test_catalog_api 201 OK, test_catalog_v2 132 OK locally; Backend CI pending on the exact tip.
