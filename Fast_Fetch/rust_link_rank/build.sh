#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PATH="$HOME/.cargo/bin:$PATH"
cargo build --release
cp target/release/libradd_link_rank_rs.so ../radd_link_rank_rs.so
echo "built ../radd_link_rank_rs.so"
