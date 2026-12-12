# Rust title cleaner — gradual replacement #2

PyO3 port of the pure hot functions in `../title_clean.py`:
`clean_display_title`, `clean_synopsis`, `normalize_rating`,
`valid_rating`, `work_core`, `work_family`, plus batch forms
`clean_display_titles` / `work_cores` (one FFI crossing per batch —
where the win is).

## Rules (owner order 2026-12-12)
- `title_clean.py` is untouched and stays the backup/fallback forever.
- `../title_clean_fast.py` uses Rust ONLY with `RADD_RUST_TITLE_CLEAN=1`
  and a cleanly importing `radd_title_clean_rs.so`. Default OFF.
- Rollback = unset the env var (or delete the .so). No caller is switched
  yet; live enable is a parent decision after v4.
- Backend CI never builds Rust (stdlib-only law); the wrapper test skips
  the Rust half when no .so is present.

## Build
```sh
sh build.sh        # cargo build --release -> ../radd_title_clean_rs.so
```
abi3 (CPython >= 3.8), no maturin/pip needed. Build on the target arch
(Mumbai/Frankfurt are aarch64; an x86_64 .so will not load there — the
wrapper then falls back to Python, by design).

## Proof (Frankfurt, 2026-12-12, rustc 1.100.1, Python 3.12.3)
Sample: 15,000 real posts (title, clean_title) from the dedup gate
backup, read-only, plus the same 15,000 title-only = 30,000 cases.
- `clean_display_title` mismatches: **0 / 30,000**
- `work_core` mismatches: **0 / 30,000** (after fixing Python `\w`
  semantics for No-category chars, e.g. "The Accountant²")
- Single-call mismatches (first 2,000): **0**
- Speed, 30k titles x3 runs: clean 0.228s Python vs 0.064s Rust
  (**3.5x**); work_core 0.349s vs 0.084s (**4.2x**)
- Combined x10 loop, separate processes x3: wall 5.88s vs 1.50s,
  CPU 5.88s vs 1.50s (**3.9x less CPU**); RSS 19.0 MB Python vs
  26.9 MB Rust (honest: the .so + compiled regexes cost ~8 MB —
  speed/CPU win, not a memory win at this scale)
- .so size: 1.97 MB

Reproduce: `python3 rust_title_clean/parity_bench.py titles.json`
(JSON list of [title, clean_title] pairs; exits non-zero on mismatch).

## Edge fix (2026-12-12 Mumbai shadow)
The live stride sample (id % 23 = 0, 10,000 posts, all 7 functions)
found 11 mismatches the 30k sample missed: semicolon-less entities
(`&amp` without `;`), Devanagari combining marks in work_core, CRLF
synopsis blank lines. Fixes: exact CPython `html.unescape` (generated
HTML5 entity table in `src/py_tables.rs`, html-escape crate dropped),
exact `str.isalnum`/`str.casefold`/Nd ranges, true `splitlines()`.
Re-proof: Mumbai stride 10,000 = **0 mismatches** (incl. imdb_rating);
30k parity = **0** (clean 0.225s vs 0.064s, work_core 0.333s vs
0.116s); edge fuzz 54,058 checks (every entity, numeric sweep,
synopsis boundaries, 20k unicode titles) = **0**.

## Search dedupe grouping (gradual replacement #5, 2026-12-12)
Profile first (HATCH synthetic 196k works): broad v1 search groups up
to 1000 candidates — `group_work_rows` 153 ms/1100 candidates (~0.8 s
live, 2026-11-23) vs ~9 ms FTS SQL, ~1.5 ms page Python, 0.4 ms
fuzzy. Python CPU binds, not DB/cache/network.
`group_work_row_indices` ports the grouping exactly (bucket order,
year-cluster union-find, subset merge first-on-ties via rarest-token
inverted index, blank cores, representative sort). Wrapper
`../search_group_fast.py`, flag `RADD_RUST_SEARCH_GROUP=1`, default
OFF, callers NOT switched; unencodable batches fall back whole.
Proof (Frankfurt): parity exact fixture + 11,000 fuzz candidates
(11x1000 batches + whole) + 3,000 unicode/entity edge cases;
1000-window median Python 68.07 ms vs Rust 6.06 ms (**11.2x**).
Reproduce: `RADD_RUST_SEARCH_GROUP=1 python3 rust_title_clean/group_parity_bench.py`
