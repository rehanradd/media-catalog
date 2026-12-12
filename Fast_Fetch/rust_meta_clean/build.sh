#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.cargo/bin:$PATH"
cargo build --release
cp target/release/libradd_meta_clean_rs.so ../radd_meta_clean_rs.so
echo "built ../radd_meta_clean_rs.so"
