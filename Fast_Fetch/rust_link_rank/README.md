# rust_link_rank — gradual replacement #3

Rust batch port of `tiers.score` / `tiers.playable` / `tiers.band_of` /
`tiers.priority_band_key` and `link_health.score_link`, behind
`link_rank_fast.py` (`RADD_RUST_LINK_RANK=1`, default OFF, Python
fallback, originals untouched).

Premise measured 2026-12-12 (HATCH): `tiers.score` ~16.4us/link, 54%
`datetime.strptime` freshness parsing; 50-link `for_release` ~0.98ms
per detail/play ranking. `link_health.score_link` alone ~2.3us (fold,
not per-request) — included on the same batch boundary.

Build (Frankfurt/aarch64 or any cargo host): `./build.sh` drops
`../radd_link_rank_rs.so` beside the wrapper. Rollback: unset the flag
or delete the .so. Callers switched 2026-12-12 (tiers batch boundary,
Python fallback on any Rust failure); live enable = flag on + restart.

Proof 2026-12-12 (Frankfurt, rustc 1.100.1, .so 454K): parity exact
10k fuzz score x3 bands + 10k playable + 10k score_link; tiers.score
6.31us -> 2.29us/item batch (2.8x); score_link 1.45 -> 1.10us (1.3x,
extraction-bound, rides along). Wrapper RSS ~23MB process total.
