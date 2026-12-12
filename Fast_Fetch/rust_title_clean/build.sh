#!/bin/sh
# Build the PyO3 extension and drop the .so beside title_clean_fast.py.
# No maturin/pip needed: cargo builds a cdylib, Python imports it by name
# (abi3, so one build serves CPython >= 3.8 on this architecture).
# Rollback: delete the .so or unset RADD_RUST_TITLE_CLEAN — Python
# title_clean.py is untouched and always the fallback.
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.cargo/bin:$PATH"
cargo build --release
cp target/release/libradd_title_clean_rs.so ../radd_title_clean_rs.so
echo "built ../radd_title_clean_rs.so"
