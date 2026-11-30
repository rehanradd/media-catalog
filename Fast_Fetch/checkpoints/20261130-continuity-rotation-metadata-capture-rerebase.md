# CONTINUITY.md rotation (metadata-capture re-rebase onto 15977be4)

The oldest session entry (T5-TMDb-fallback transience) rotated out of `CONTINUITY.md` verbatim during the re-rebase of dataflag-metadata-capture onto main 15977be4 (adult-home-leak gate landed), to hold the index under its 12,000-byte budget.

## 2026-11-30 - T5-TMDb-fallback transience: write the TMDb repair back to posts
- A TMDb-sourced repair reverted to NULL at the next rebuild (projection re-votes from posts only; guard has no TMDb fallback by design). Fix on branch dataflag-t5-tmdb-fallback from 811f8f0f: repair --apply stamps the TMDb poster onto the work's earliest post (direct + post_sources paths, tmdb/imdb fallback; --no-write-back opts out). catalog_v2 untouched. Tests: 6 new in test_backfill_tmdb (56/56), rebuild-survival test in test_catalog_v2 (126/126), docs 22. LANDED 21:05 @ b65036de (main a6c32205).
