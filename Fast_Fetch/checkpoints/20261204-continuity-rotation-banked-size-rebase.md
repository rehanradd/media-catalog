## 2026-12-04 - TMDb release-date backfill Phase 1 (backend-tmdb-phase1-release-date, unlanded)
- Only 13,100 / 462,128 posts dated (2.8%); no backfill script wrote posts.release_date. Fix: "release_date" joins FIELDS + FIELD_COLUMN (+ FIELD_SOURCES ("tmdb",)); TmdbSource._detail carries the full release_date / first_air_date alongside the year; to_post_updates validates strict YYYY-MM-DD + real date (parse_release_date), drops the rest — a bare year never lands in release_date.
- Title/year guard already upstream (match_candidate: same words, year ±1); a miss is a miss. Fill-only-empty guard in _apply_plan reused; site pass propagates a dated sibling.
- TMDb key: NOT set (both vars unset on VM and hatch, read-only check). Cinemeta releaseInfo is year-only ("1994", "2008–2013") — it cannot feed release_date, so Phase 2 batch 2 as written won't yield dates.
- Tests: 10 new (ReleaseDateTests): field, validation, to_post_updates, TMDb detail (movie/TV/none), wrong-title + wrong-year attach no date, _apply_plan never overwrites, site-pass propagation. Fail pre-fix (3 failures + 4 errors, code stashed). Local: test_metadata_backfill 105/105, test_docs_invariants OK.
- Dry-run: --dry-run --limit 500 --only release_date on gate-backup-20261204-poster-guard.db (no copy; read-only) → 407 site-pass fills, 0 API (no key).
- Rebase onto main 1dc611a6 (urlparse landed): CONTINUITY.md conflict only; urlparse entry rotated out to `checkpoints/20261204-continuity-rotation-tmdb-phase1-rebase.md` (ceiling 12,000 B). Code unchanged; CI re-run on the new tip. Do NOT merge - parent gates.

- **2026-12-04 — rotated out:** the oldest session entry (Verify-fold subset check) — verbatim in `checkpoints/20261204-continuity-rotation-sweep-fail-soft-lock.md`.
- **2026-12-04 — rotated out:** the oldest session entry (Projector-prune) — verbatim in `checkpoints/20261204-continuity-rotation-sweep-fail-soft-rebase.md`.
- **2026-12-04 — rotated out:** the three oldest rotation pointers — verbatim in `checkpoints/20261204-continuity-rotation-sweep-fail-soft-rebase.md`.
