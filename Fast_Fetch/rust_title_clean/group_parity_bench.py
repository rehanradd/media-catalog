#!/usr/bin/env python3
"""Parity + benchmark for Rust group_work_rows (replacement #5).

Run on Frankfurt with the built .so beside Fast_Fetch/:
    RADD_RUST_SEARCH_GROUP=1 python3 rust_title_clean/group_parity_bench.py

Proves exact group/order parity on >=10k fuzz candidates (search-sized
1000-batches + one whole 10k grouping) and benchmarks the 1000-cap
search window Python vs Rust. Exits non-zero on any mismatch.
"""

import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import search_group_fast as fast
import title_clean
from test_rust_search_group import FIXTURE, _fuzz_candidates, _ids


def main():
    if not fast.rust_active():
        print("FAIL: Rust grouping not active "
              "(set RADD_RUST_SEARCH_GROUP=1 and build the .so)")
        return 1
    assert _ids(fast.group_work_rows(FIXTURE)) == \
        _ids(title_clean.group_work_rows(FIXTURE)), "fixture mismatch"
    cands = _fuzz_candidates(10_000)
    batches = [cands[i:i + 1000] for i in range(0, len(cands), 1000)]
    for batch in batches:
        assert _ids(fast.group_work_rows(batch)) == \
            _ids(title_clean.group_work_rows(batch)), "batch mismatch"
    assert _ids(fast.group_work_rows(cands)) == \
        _ids(title_clean.group_work_rows(cands)), "10k mismatch"
    print(f"parity exact: fixture + {len(cands)} candidates "
          f"({len(batches)}x1000 batches + whole)")

    window = _fuzz_candidates(1000, seed=7)[:1000]
    for name, fn in (("python", title_clean.group_work_rows),
                     ("rust", fast.group_work_rows)):
        times = []
        for _ in range(7):
            t0 = time.perf_counter()
            fn(window)
            times.append(time.perf_counter() - t0)
        print(f"{name} 1000-window: median "
              f"{statistics.median(times) * 1000:.2f}ms "
              f"min {min(times) * 1000:.2f}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
