# rust_meta_clean — gradual replacement #4

Rust batch port of the metadata/synopsis/title-cleaning leftovers:
serve-time list curation in `redact.py` (`scrub_text`, `public_list`, `curate_genres`,
`clean_text_list`, `clean_text_value`, `is_placeholder_value`,
`_clean_tokens`) and pure text helpers in `metadata_backfill.py`
(`clean_text`, `split_names`, `parse_genres`, `normalize_title`,
`normalize_release_date`, `parse_year`), behind `meta_clean_fast.py`
(`RADD_RUST_META_CLEAN=1`, default OFF, Python fallback, originals
untouched). `title_clean.py` is already Rust (#2); `group_work_rows`
stays Python (dict-shaped search dedupe, not batch text).

Premise measured 2026-12-12 (HATCH): `public_list` ~30.7us/row per
projected post, `curate_genres` ~6.5us + `clean_text_list` ~4.6us per
detail/browse row, `metadata_backfill.clean_text` ~58us on a synopsis,
`normalize_release_date` ~15us (strptime).

Exactness: generated Unicode 15.0 casefold + NFKD-fold tables
(`src/py_tables.rs`, regenerate from CPython, do not hand-edit);
wrapper guards lone-surrogate and JSON float/nested items back to
Python where `str()` of the parsed value is observable.

Build (Frankfurt/aarch64 or any cargo host): `./build.sh` drops
`../radd_meta_clean_rs.so` beside the wrapper. Rollback: unset the
flag or delete the .so. Callers are NOT switched; live enable is a
parent decision after parity + benchmark proof recorded here.

Proof 2026-12-12 (Frankfurt, rustc 1.100.1, .so 1.8MB): parity exact
10k fuzz list values x4 fns + 10k dates + 10k synopses + 20k scrub
titles; cold/unique bench public_list 31.6->13.9us (2.3x), scrub_text
23.3->7.1us (3.3x), mb_clean_text 19.1->7.0us (2.7x),
normalize_release_date 14.1->1.8us (8.0x); curate_genres 3.8->3.1us
(1.2x, wrapper-bound, rides along). Python scrub_text is memoized, so
repeated strings flatter Python; unique is the honest comparison.
