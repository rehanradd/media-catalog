# Rotated out of Fast_Fetch/CONTINUITY.md — 2026-12-05 (download-verified-links rebase)

The oldest session entries, moved out verbatim during the rebase of
`download-verified-links` onto main `2159bd73` to keep CONTINUITY.md under
its 12,000-byte ceiling.

## 2026-12-05 - Vidout test isolation (unlanded)
- Test-only: vidout test stubs resolve_vidout_playlist -> None. FIX1 live fetch + mocked failing probe -> stale_probe_failed (main CI 2x, branch tip passed, same code). Local 258/258.

## 2026-12-05 - Projection carry-over fix (backend-projection-carryover-fix, unlanded)
- (a) Fill-only-empty upsert: metadata columns (synopsis, genres, languages, country, industry, imdb_rating, imdb_id, tmdb_id, poster_url, backdrop_urls, year, runtime_minutes, director, cast_names) are COALESCE(NULLIF(stored, ''), excluded) on conflict; identity/rollup columns stay unconditional. A re-projection that recomputes a field as NULL can no longer wipe the stored value. Trade-off: a work keeps its first-ever value, never upgrades.
- (b) First-valid-rating: absorb() only accepts a rating valid_rating() allows, so "100"/"25" no longer blocks a later valid one (60 works). (c) Runtime: parse_duration_minutes() — strict 5-600 min, "NN min"/"Hh Mmin"/"Hh"/"HH:MM:SS"/"MM:SS"/bare int (>600 = seconds); posts.duration carried into best["runtime_minutes"], label-derived _derive_work_runtimes stays the NULL-only fallback. (d) director/cast_names columns on cat_works (DDL + _migrate_projection_columns), first non-placeholder donor. (e) Remap-aware year: accumulator keeps remapped_year; year = native_year, else remapped_year, else head year (~10 works).
- Tests: 11 new in test_catalog_v2.CarryoverFixTests (parser formats/rejects, post duration carries + wins over label, first-valid-rating + invalid-only NULL, fill-only-empty never clobbers/upgrades + fills when empty, director/cast + placeholder, remapped-year fallback). Existing test_reset_false_refreshes_changed_fields_and_keeps_probe_state updated: it pinned old overwrite for poster/rating, now asserts fill-only-empty keeps first values. Local: test_catalog_v2 153/153, test_database 258/258, test_catalog_api 208/208, test_docs_invariants 22/22, + 5 more projection suites green. Rotation: speed-ups entry + three oldest pointers out to checkpoints/20261205-continuity-rotation-projection-carryover.md. Do NOT merge/push/gate — parent runs CI + the gated run; orphan sweep is separate.
