#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.cargo/bin:$PATH"
cargo build --release
cp target/release/libradd_release_desc_rs.so ../radd_release_desc_rs.so
echo "built ../radd_release_desc_rs.so"
