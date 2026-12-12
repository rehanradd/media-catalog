# Rust gradual replacement #4 — metadata cleaning leftovers (2026-12-12)

Owner order: keep doing Rust until the perfect Python+Rust combo.
Profile first: title_clean already Rust (#2); the hot leftovers were
serve-time list curation in redact.py (public_list ~30.7us/row,
scrub_text ~52us cold/unique, curate_genres ~6.5us) and
metadata_backfill text helpers (clean_text ~58us synopsis,
normalize_release_date ~15us strptime). group_work_rows stays Python.

Built beside Python, originals untouched, flag OFF default
(RADD_RUST_META_CLEAN=1 + .so, import-failure fallback, callers not
switched): Fast_Fetch/rust_meta_clean/ (PyO3), meta_clean_fast.py
batch twins, test_rust_meta_clean.py in Backend CI. Needles passed
per batch from redact._NEEDLES_BY_LENGTH so set_needles stays exact;
JSON float/nested items guarded inside Rust (None -> Python);
generated Unicode 15.0 casefold/NFKD/entity tables.

Proof (Frankfurt): parity exact 10k fuzz list x4 + 10k dates + 10k
synopses + 20k scrub titles. Cold/unique: public_list 2.3x,
scrub_text 3.3x, mb_clean_text 2.7x, date 8.0x; curate_genres 1.2x
(wrapper-bound, rides along). Live enable = parent decision:
build .so on Mumbai, switch callers to batch, flag on + restart.

Caller switch (2026-12-12 enable lane): redact.project/project_many/
scrub collect list/text cleaning across the row/page/tree and cross
once per kind; catalog_api browse page + detail genres/languages/
country/industry batch via _cleaned_work_fields. Flag off never
imports the wrapper; any Rust failure falls back to Python.
