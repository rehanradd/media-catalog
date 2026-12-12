# Rust gradual replacement #6 — release label parser (2026-12-12)

Owner order: keep doing Rust until the perfect Python+Rust combo.
Profile first (crawler/parser/resolver pure loops): the hot one is
`release_descriptor.describe()` — ~472us/call HATCH (~246us Frankfurt),
paid per release in projection (1.86M releases) and per detail print.
Pure regex parsing, no I/O. Host classification/resolver loops are
network/DB-bound by comparison.

Built beside Python, original untouched, flag OFF default
(RADD_RUST_RELEASE_DESC=1 + .so, import-failure fallback, callers not
switched): Fast_Fetch/rust_release_desc/ (PyO3 + regex crate, patterns
generated from the Python constants into src/tables.rs),
release_desc_fast.py describe_batch twin, test_rust_release_desc.py in
Backend CI. Exactness guard: non-str / non-ASCII / control-char rows
answered by Python even with flag on. One Python lookahead
(season pattern) rewritten equivalently for the regex crate.
Decimal size rounding reproduced exactly (round-half-even).

Proof (Frankfurt): parity exact 12,009/12,009 fuzz+edge rows
(incl. phantom-range, unicode, None/int fields, 5000-char title).
Benchmark 2,000-row batch: Python 245.9us/call -> Rust 39.8us/call
= 6.2x. Live enable later: caller switch (catalog_v2 projection,
tiers) + .so on Mumbai + flag + API restart, parent proof review.
