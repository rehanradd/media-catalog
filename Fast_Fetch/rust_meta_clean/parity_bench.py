#!/usr/bin/env python3
"""Parity + benchmark for rust_meta_clean. Run with flag on + .so built:
RADD_RUST_META_CLEAN=1 python3 -S rust_meta_clean/parity_bench.py"""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import meta_clean_fast as fast, metadata_backfill as mb, redact
from test_rust_meta_clean import _fuzz_dates, _fuzz_list_values

assert fast.rust_active(), "build the .so and set RADD_RUST_META_CLEAN=1"
values = _fuzz_list_values(10_000)
dates = _fuzz_dates(10_000)
assert fast.public_list_batch(values) == [redact.public_list(v) for v in values]
assert fast.curate_genres_batch(values) == [redact.curate_genres(v) for v in values]
assert fast.clean_text_list_batch(values) == [redact.clean_text_list(v) for v in values]
assert fast.mb_parse_genres_batch(values) == [mb.parse_genres(v) for v in values]
assert fast.mb_normalize_release_date_batch(dates) == [mb.normalize_release_date(v) for v in dates]
syn = ["A  long   synopsis with\n\nnewlines and tabs " * 10] * 10_000
assert fast.mb_clean_text_batch(syn) == [mb.clean_text(v) for v in syn]
print("parity exact: 10k list values x4 fns, 10k dates, 10k synopses")

def bench(label, fn, n):
    best = min(_time(fn) for _ in range(3))
    print(f"{label}: {best/n*1e6:.2f} us/item")
    return best
def _time(fn):
    t = time.perf_counter(); fn(); return time.perf_counter() - t

# Unique values per rep: Python scrub_text is memoized, so repeated
# strings flatter Python (~0.2us); cold/unique is the serve reality
# for fresh titles.
_counter = [0]
def fresh():
    _counter[0] += 1
    c = _counter[0]
    return [f'["Action{c}x{i}", "Sci-Fi", "NETFLIX"]' for i in range(10_000)]

for label, py, rs in [
    ("public_list", lambda: [redact.public_list(v) for v in fresh()],
     lambda: fast.public_list_batch(fresh())),
    ("scrub_text", lambda: [redact.scrub_text(f"Movie {_counter[0]} {i} Rogmovies") for i in range(10_000)],
     lambda: fast.scrub_text_batch([f"Movie {_counter[0]} {i} Rogmovies" for i in range(10_000)])),
    ("curate_genres", lambda: [redact.curate_genres(v) for v in fresh()],
     lambda: fast.curate_genres_batch(fresh())),
    ("mb_clean_text", lambda: [mb.clean_text(v) for v in syn],
     lambda: fast.mb_clean_text_batch(syn)),
    ("mb_date", lambda: [mb.normalize_release_date(v) for v in dates],
     lambda: fast.mb_normalize_release_date_batch(dates)),
]:
    p = bench(f"python {label} 10k", py, 10_000)
    r = bench(f"rust   {label} 10k", rs, 10_000)
    print(f"{label} speedup {p/r:.1f}x")
