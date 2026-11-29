# CONTINUITY.md rotation — filesize rebase onto cb0c7f8d (2026-11-30)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the rebase of dataflag-filesize onto main cb0c7f8d, to bring the index back under its 12,000-byte budget.

## Rotated session entry (verbatim)

## 2026-11-29 - data flag 4: fileSizeBytes=513 floor
- Live read-only: 26 rows =513, all pixeldrain/active; releases.size proves bogus (2.72GB, 450MB, 1.81GB). Cause: classify_probe took Content-Length at face value; Range bytes=0-512 gets 206 + CL 513 (slice) + Content-Range total. Fix: Range-aware size + 1 MiB floor on file verdicts; same floor in verdict_for. Repair: repair_implausible_sizes.py (dry-run; --apply restores true size or NULLs, gate-time). Tests: probe_classify 32, link_state 45, database 249, current_hosts 91. Branch dataflag-filesize-floor @ c78072a0.

## Rotated-out index bullets (verbatim)

- **2026-11-29 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261129-continuity-rotation-item14.md`.
- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase.md`.
