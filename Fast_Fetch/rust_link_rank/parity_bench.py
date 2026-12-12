#!/usr/bin/env python3
"""Parity + benchmark for rust_link_rank. Run with flag on + .so built:
RADD_RUST_LINK_RANK=1 python3 -S rust_link_rank/parity_bench.py"""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import link_rank_fast as fast, tiers, link_health
from test_rust_link_rank import _fuzz_links, _fuzz_results

assert fast.rust_active(), "build the .so and set RADD_RUST_LINK_RANK=1"
links = _fuzz_links(10_000)
for band, pkey in [("1080p", "1080p"), ("720p", "hd"), ("unspecified", "unspecified")]:
    assert fast.score_batch(links, band, pkey) == [tiers.score(l, band, pkey) for l in links], band
assert fast.playable_batch(links) == [tiers.playable(l) for l in links]
results = _fuzz_results(10_000)
temps = [i % 2 for i in range(len(results))]; seq = [(i % 6) - 1 for i in range(len(results))]
assert fast.score_link_batch(results, temps, seq) == [
    link_health.score_link(r, is_temporary=t, service_tier=s)
    for r, t, s in zip(results, temps, seq)]
print("parity exact: 10k score x3 bands, 10k playable, 10k score_link")

def bench(label, fn, n):
    best = min(_time(fn) for _ in range(3))
    print(f"{label}: {best/n*1e6:.2f} us/item")
    return best
def _time(fn):
    t = time.perf_counter(); fn(); return time.perf_counter() - t

py = bench("python tiers.score 10k", lambda: [tiers.score(l, "1080p", "1080p") for l in links], 10_000)
rs = bench("rust   score_batch 10k", lambda: fast.score_batch(links, "1080p", "1080p"), 10_000)
print(f"score speedup {py/rs:.1f}x")
py = bench("python score_link 10k", lambda: [link_health.score_link(r) for r in results], 10_000)
rs = bench("rust   score_link_batch 10k", lambda: fast.score_link_batch(results), 10_000)
print(f"score_link speedup {py/rs:.1f}x")
