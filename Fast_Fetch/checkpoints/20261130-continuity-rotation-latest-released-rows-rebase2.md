# 2026-11-30 — CONTINUITY.md rotation (latest-released-rows re-rebase2 onto 7cc143bd)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the re-rebase of app-latest-released-rows onto main 7cc143bd (penguin-episodes gate + re-pin landed), to bring the index back under its 12,000-byte budget. Nothing was reworded or summarized.

## Rotated-out pointers (verbatim)

- **2026-11-30 — rotated out:** the ten oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-t5tmdb-rebase.md`.
- **2026-11-30 — rotated out:** the seventeen oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-pixeldrain-rebase.md`.
- **2026-11-30 — rotated out:** the four oldest session entries (Embedpk, Crack-xfs, Pixeldrain rebases, Adult content on Home) — verbatim in `checkpoints/20261130-continuity-rotation-adult-home-leak.md`.
- **2026-11-30 — rotated out:** the one rotation bullet plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows.md`.
- **2026-11-30 — rotated out:** the three oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase.md`.

## Rotated-out session entries (verbatim)

## 2026-11-30 - Latest-released rows: sort=released feed + New releases rail
- Home row 1 is now "New releases" (`GET /api/v1/posts?sort=released`): parseable YYYY-MM-DD release_date, already released (<= today UTC), release_date DESC / created_at DESC / id DESC, 18+ excluded at post level (adult_clause) and work level (NOT EXISTS over cat_work_sites, seeking on idx_cat_work_sites_post — verified live on the merged catalog, 662,512 bridge rows). Window: today, else this week (today + 7 days), else most recent, via two LIMIT 1 probes per request. Two-step path like newest; full keyset cursor support (2 keys) on offset + search-dedupe paths. Schema: idx_cat_work_sites_post added to the projection DDL (live already has it). App: new first rail (v1 only — v2 has no release_date), hero rides row 1 (stale panel hero falls back to it before "Recently added"), no "See all" (Browse cannot sort by release_date); warm worker fetches it straight from v1. Tests: 8 new API tests in test_home_rails (74/74), rail/hero/warm tests updated; test_database 252 OK, test_catalog_v2 125 OK, test_posts_query_plan 8 OK, test_redact 128 OK (re-run; first run 3 errors in the documented HTTP-timeout flake family), docs 22 OK, manifest 10 OK. Branch app-latest-released-rows @ 3643a799 (rebased onto main b65036de after the t5-fallback gate landed); Backend + Android CI dispatched on the exact tip; gate-ready only. Follow-up owed (not in this branch): TMDb release-date backfill — only 3,707/462,075 posts carry a parseable YYYY-MM-DD release_date (0.8%), 709 of them 2026 releases; 14 released in the last 7 days, 0 today.

## 2026-11-30 - Adult-home-leak rebase onto a6c32205 (t5-fallback landed)
- Rebased `dataflag-adult-home-leak` (51dde492) onto main a6c32205; single-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers (main's 1 + adult's 2); the Pixeldrain rebase entry stays rotated out (verbatim in `20261130-continuity-rotation-adult-home-leak.md`); count claim 247→249 / 244→246 dated (verified against `ls checkpoints/*.md` minus README). No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-11-30 - Penguin re-rebase onto 15977be4 (adult-home-leak gate landed)
- Rebased `dataflag-penguin-episodes` (b370bd14) onto main 15977be4; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers; the two oldest session entries (T5, Penguin build) rotated verbatim into `20261130-continuity-rotation-penguin-rerebase.md`; count claim 249→252 / 246→249 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
