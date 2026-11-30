# 2026-11-30 — CONTINUITY.md rotation (latest-released-rows re-rebase3 onto 317fa455)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the re-rebase of app-latest-released-rows onto main 317fa455 (live-health gate + re-pin landed), to bring the index back under its 12,000-byte budget. Nothing was reworded or summarized.

## Rotated-out pointers (verbatim)

- **2026-11-30 — rotated out:** the seven oldest rotation pointers plus the two oldest session entries (Penguin re-rebase onto 15977be4; Live-health re-rebase onto 7cc143bd) — verbatim in `checkpoints/20261130-continuity-rotation-live-health-rerebase2.md`.
- **2026-11-30 — rotated out:** the three oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase2.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-29 T3: My Penguin Friend dedupe) + the five oldest rotation pointers — verbatim in `checkpoints/20261130-continuity-rotation-penguin.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-30 Pixeldrain rebase onto 16bce784) — verbatim in `checkpoints/20261130-continuity-rotation-penguin-rebase.md`.
- **2026-11-30 — rotated out:** the two oldest session entries (T5-TMDb-fallback, Penguin S1 phantom episodes) — verbatim in `checkpoints/20261130-continuity-rotation-penguin-rerebase.md`.
- **2026-11-30 — rotated out:** the one rotation bullet plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows.md`.
- **2026-11-30 — rotated out:** the three oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase.md`.

## Rotated-out session entries (verbatim)

## 2026-11-30 - Sweep (c): watchdog A1 false-CRIT fix
- Branch sweep/watchdog-a1-false-crit-20261130: A1 falls back to pgrep nohup serve (unit dead by design); was crit every run since ≥27 Nov. Tests 4 new, 20/20 local. Full log: checkpoints/20261130-sweep-jobs-health.md.

## 2026-11-30 - Sweep (a) live service health: art redirect crash
- Branch `sweep-live-health-art-redirect-20261130` off cb0c7f8d. FOUND: `_serve_art` UnicodeEncodeError crash (15/23 tracebacks, 215,502 rows); fix `redact.safe_location_url()` + 8 tests. Note: `checkpoints/20261130-sweep-live-health-art-redirect.md`.

## 2026-11-30 - Penguin re-rebase onto 15977be4 (adult-home-leak gate landed)
- Rebased `dataflag-penguin-episodes` (b370bd14) onto main 15977be4; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers; the two oldest session entries (T5, Penguin build) rotated verbatim into `20261130-continuity-rotation-penguin-rerebase.md`; count claim 249→252 / 246→249 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-11-30 - Latest-released rows re-rebase2 onto 7cc143bd (penguin gate landed)
- Rebased `app-latest-released-rows` (e9c95ab2) onto main 7cc143bd; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides' rotated-out pointers (main's 6 + branch's 2); the three oldest rotation bullets plus the two oldest session entries (Rows build, Adult rebase) rotated verbatim into `20261130-continuity-rotation-latest-released-rows-rebase2.md`; count claim 254→255 / 251→252 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
