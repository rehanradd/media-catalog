#!/usr/bin/env python3
"""Parity + benchmark: Rust title cleaner vs Python original.

Usage: parity_bench.py <titles.json>   # JSON list of [title, clean_title]
Run from Fast_Fetch/ with radd_title_clean_rs.so built (build.sh).
Exits non-zero on ANY byte mismatch. Benchmarks 3 runs each, batch forms.
"""

import json
import resource
import sys
import time

sys.path.insert(0, ".")
import title_clean as py
import radd_title_clean_rs as rs


def main():
    items = [(t, c) for t, c in json.load(open(sys.argv[1], encoding="utf-8"))]
    print(f"titles: {len(items)}")

    py_clean = [py.clean_display_title(t, c) for t, c in items]
    rs_clean = rs.clean_display_titles(items)
    bad = [(items[i], py_clean[i], rs_clean[i])
           for i in range(len(items)) if py_clean[i] != rs_clean[i]]
    print(f"clean_display_title mismatches: {len(bad)}")
    for row in bad[:10]:
        print("  MISMATCH", row)

    titles = [t or c or "" for t, c in items]
    py_core = [py.work_core(t) for t in titles]
    rs_core = rs.work_cores(titles)
    bad_core = [(titles[i], py_core[i], rs_core[i])
                for i in range(len(titles)) if py_core[i] != rs_core[i]]
    print(f"work_core mismatches: {len(bad_core)}")
    for row in bad_core[:10]:
        print("  MISMATCH", row)

    # Single-call parity too (FFI per call path).
    single_bad = sum(
        1 for i, (t, c) in enumerate(items[:2000])
        if rs.clean_display_title(t, c) != py_clean[i])
    print(f"single-call mismatches (first 2000): {single_bad}")

    if bad or bad_core or single_bad:
        sys.exit(1)

    for label, fn in [
        ("python clean_display_title", lambda: [py.clean_display_title(t, c) for t, c in items]),
        ("rust   clean_display_titles(batch)", lambda: rs.clean_display_titles(items)),
        ("python work_core", lambda: [py.work_core(t) for t in titles]),
        ("rust   work_cores(batch)", lambda: rs.work_cores(titles)),
    ]:
        times = []
        for _ in range(3):
            start = time.perf_counter()
            fn()
            times.append(time.perf_counter() - start)
        print(f"{label}: " + " ".join(f"{t:.3f}s" for t in times))
    print(f"max RSS: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.1f} MB")


if __name__ == "__main__":
    main()
