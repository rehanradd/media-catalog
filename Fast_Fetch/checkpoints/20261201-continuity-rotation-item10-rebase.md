# Rotated out of Fast_Fetch/CONTINUITY.md (2026-12-01, item-10 retry re-rebase)

The lines below were moved verbatim to bring the index back under its 12,000-byte budget.

- **2026-12-01 — rotated out:** the two oldest session entries (Live-health re-rebase onto 3f00da53; Latest-released rows re-rebase3 onto 317fa455) — verbatim in `checkpoints/20261201-continuity-rotation-item10retry-rewrite.md`.
- **2026-12-01 — rotated out:** the seven oldest rotation pointers plus the three oldest session entries (Metadata-capture re-rebase2 onto 7cc143bd; Metadata-capture re-rebase onto 15977be4; Live-health re-rebase onto 3f00da53) — verbatim in `checkpoints/20261201-continuity-rotation-metadata-capture-rebase.md`.
- **2026-11-30 — rotated out (re-rebase3, CI-fix replay):** the four oldest rotation pointers plus the two oldest session entries (Latest-released rows re-rebase2 onto 7cc143bd, updated; Latest-released rows: CI fix) — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase3.md`.
- **2026-11-30 — rotated out:** the seven oldest rotation pointers plus the two oldest session entries (Penguin re-rebase onto 15977be4; Latest-released rows re-rebase2 onto 7cc143bd) — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase3.md`.
## 2026-11-30 - Item-10 retry pass (release-less posts/works)
- Branch `dataflag-item10-retry` from `cb0c7f8d` (tip `b64623f3`): audit + requeue script, moviesflix pending-mark fix, 18 tests. Live 1,349 posts / 1,240 works: A 780, B 168+0, D 115, manual 285, stale 4. NOT gated; no live writes. Note: `checkpoints/20261130-item10-retry-audit.md`. T3 entry rotated verbatim into `checkpoints/20261130-continuity-rotation-item10retry.md`.

## 2026-11-30 - Latest-released rows re-rebase3 onto 317fa455 (live-health gate landed)
- Rebased `app-latest-released-rows` (37933b1b) onto main 317fa455; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the eleven oldest rotation pointers plus the seven oldest session entries rotated verbatim into `20261130-continuity-rotation-latest-released-rows-rebase3.md` (in two rounds: on the log commit and on replaying the CI-fix commit); count claim 258→262 / 255→259 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
