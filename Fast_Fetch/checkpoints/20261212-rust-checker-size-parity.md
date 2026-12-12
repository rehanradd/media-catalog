# Rust checker size_bytes parity — 12 Dec 2026

10k shadow (10,200 probed): ok-agreement 98.77%, exact 98.38%.
Diffs: megacartoons 503 flap (125, timing), Pixeldrain size_bytes
0 vs 94 (39, real), 1 timeout/502.

Root cause: ureq adds `Accept-Encoding: gzip`, decompresses, strips
Content-Length. Python http.client sends no AE, reads identity CL.
Fix: probe sends `Accept-Encoding: identity`. Verified live:
Pixeldrain dead-file HEAD 404 size_bytes 0 -> 94, cargo test 5/5.

Next: re-shadow 10k at 2 shadow lanes; switch one production lane
only if ok-agreement >= 99%. Rollback = restart Python lane.
