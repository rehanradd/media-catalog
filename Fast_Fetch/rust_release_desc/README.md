# rust_release_desc — gradual replacement #6

Rust batch port of `release_descriptor.describe()` (release label ->
structured print), behind `release_desc_fast.py`
(`RADD_RUST_RELEASE_DESC=1`, default OFF, Python fallback, original
untouched, callers not switched).

Premise measured 2026-12-12: describe() ~472us/call HATCH, paid per
release in projection (1.86M releases) and per detail print; pure
regex parsing. Patterns in `src/tables.rs` are generated from the
Python constants — regenerate, do not hand-edit. Wrapper guards
non-str / non-ASCII / control-char rows back to Python.

Build: `./build.sh` drops `../radd_release_desc_rs.so` beside the
wrapper. Rollback: unset the flag or delete the .so.

Proof 2026-12-12 (Frankfurt): parity exact 12,009/12,009 fuzz+edge;
2,000-row batch Python 245.9us/call -> Rust 39.8us/call = 6.2x.
