# Speed lane post-v4 — 2026-12-12

Audit first, premise check: nginx micro-cache (lock, stale, background
update, X-Cache-Status, bypass+no_cache on auth, never-cache on
play/download/probes/account) was ALREADY live on every browse/search
route (Session 125); serve pragmas already centralised in
`db_pragmas.py` (WAL/NORMAL/64MiB cache/256MiB mmap/temp MEMORY/
busy 30s); FTS5 already live (`cat_works_fts`, `fts_posts`, trigram).
Measured: cache HIT 0.013-0.038 s; v2 search origin median ~0.08 s
(max 0.49 s broad terms); v2 browse origin 0.24-0.66 s. The real
defect was v1 posts origin 6.5-10.3 s (503 search_timeout under fold):
the exact-total COUNT(*) walks ~238k posts through adult-fold +
serve-gate EXISTS legs over wide ledger rows.

Fix: `idx_posts_visibility (id) WHERE is_18_plus IS NULL OR = 0` (partial; the plain (is_18_plus,id) shape regressed the media-search plan to multi-index OR + temp sort, caught by test_media_search) +
`idx_cat_work_sites_post_work (post_id, work_id)` covering indexes
(init_db + projection DDL), and a 60 s in-process cache for large
(>=5000) v1 totals keyed by WHERE+params+DB path; page rows stay
exact/adult-checked per request, small totals never cached. Scratch
bench of the exact predicate: 0.82 s -> 0.49 s warm (bridge index
alone). Tests: `test_speed_indexes_total_cache.py` 5/5, CI-registered.

Open: Mumbai sqlite3 is 3.45.1 (< 3.51.3 WAL-reset patch) — upgrade
is a separate owner-visible lane, not done here.
