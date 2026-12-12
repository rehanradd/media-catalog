# Rust search dedupe grouping — gradual replacement #5 (2026-12-12)

Profile (HATCH, synthetic 196k-work catalog, no Mumbai load): search/
browse Python page ~1.5 ms, FTS SQL ~9 ms, fuzzy 0.4 ms/200, but
`title_clean.group_work_rows` 153 ms median for 1100 candidates
(broad v1 search window cap 1000; ~0.8 s live measured 2026-11-23).
Python CPU binds — DB/cache/network do not.

Built beside Python (original untouched): `group_work_row_indices`
in `rust_title_clean/` (exact bucket/year-cluster/subset-merge/
representative ordering; rarest-token inverted index replaces the
quadratic scan), wrapper `search_group_fast.py` flag
`RADD_RUST_SEARCH_GROUP=1` default OFF, import/old-.so/unencodable
fallback whole-batch, callers NOT switched.

Proof (Frankfurt): parity exact fixture + 11,000 fuzz candidates
(11x1000 + whole) + 3,000 unicode/entity edge cases, fallback
preserves even Python exceptions; 1000-window median Python
68.07 ms vs Rust 6.06 ms = 11.2x. Live enable = parent decision
(caller switch in viewer/catalog_api dedupe + .so deploy + flag).

Enable (2026-12-12): serve-time callers viewer/catalog_api/
panel_feed import search_group_fast as title_clean (flag off =
Python, pinned by test); dedup_fold stays Python. Live = rebuilt
radd_title_clean_rs.so (with group_work_row_indices) on Mumbai +
RADD_RUST_SEARCH_GROUP=1 alongside title/link-rank/meta-clean.
Rollback = restart API without the flag.
