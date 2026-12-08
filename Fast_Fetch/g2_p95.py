#!/usr/bin/env python3 -S
"""G2 spike p95 sampler (runs on the VM): samples two light API endpoints
every 2 s and logs latency. Started before the freeze, covers pre/during/post.
Stdlib only.
"""
import argparse
import time
import urllib.request

ENDPOINTS = [
    ("posts", "http://127.0.0.1:8080/api/v1/posts?q=test"),
    ("work", "http://127.0.0.1:8080/api/v2/works/159655"),
]


def sample(url):
    t0 = time.time()
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            resp.read(4096)
            return resp.status, (time.time() - t0) * 1000.0
    except Exception as e:  # noqa: BLE001
        return f"ERR:{type(e).__name__}", (time.time() - t0) * 1000.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=1800)
    ap.add_argument("--out", default="/tmp/g2-p95.csv")
    args = ap.parse_args()
    end = time.time() + args.seconds
    with open(args.out, "a", buffering=1) as fh:
        fh.write("ts_utc,endpoint,status,latency_ms\n")
        i = 0
        while time.time() < end:
            name, url = ENDPOINTS[i % len(ENDPOINTS)]
            status, ms = sample(url)
            fh.write(f"{time.strftime('%H:%M:%S', time.gmtime())},{name},{status},{ms:.1f}\n")
            i += 1
            time.sleep(2)


if __name__ == "__main__":
    main()
