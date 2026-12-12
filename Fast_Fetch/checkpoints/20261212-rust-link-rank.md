# Rust gradual replacement #3 — link ranking (2026-12-12)

Premise measured: `link_health.score_link` alone is weak (~2.3us HATCH,
fold path, not per-request). Real hot ranking is `tiers.score`
~16.4us/link HATCH (54% `datetime.strptime`), 50-link `for_release`
~0.98ms, paid per detail/play ranking.

Built beside Python, flag OFF; callers switched 2026-12-12 enable lane
(tiers.score_batch/playable_batch lazy env-gated, Python fallback):
`rust_link_rank/` PyO3 crate + `link_rank_fast.py`
(`RADD_RUST_LINK_RANK=1`) + `test_rust_link_rank.py` in Backend CI.
Batch twins: score/playable/band_of/priority_band_key/score_link.

Proof (Frankfurt): parity exact 10k fuzz score x3 bands, 10k playable,
10k score_link; score 6.31->2.29us/item (2.8x), score_link 1.3x.
Live enable = .so on Mumbai + RADD_RUST_LINK_RANK=1 + API restart;
rollback = unset flag + restart.
