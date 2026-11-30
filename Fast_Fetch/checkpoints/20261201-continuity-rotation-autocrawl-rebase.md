# CONTINUITY.md rotation — autocrawl lock hardening re-rebase onto 0bfc617b (2026-12-01)

The four oldest rotation pointers plus the two oldest session entries rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the re-rebase of sweep-autocrawl-lock-hardening onto main 0bfc617b (metadata-capture gate landed), to bring the index back under its 12,000-byte budget.

## Rotated out (verbatim)

- **2026-12-01 — rotated out:** the oldest session entry (Live-health re-rebase onto 3f00da53) — verbatim in `checkpoints/20261201-continuity-rotation-autocrawl-lock-hardening.md`.
- **2026-11-30 — rotated out:** the seven oldest rotation pointers plus the two oldest session entries (Penguin re-rebase onto 15977be4; Latest-released rows re-rebase2 onto 7cc143bd) — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase3.md`.
- **2026-11-30 — rotated out (re-rebase3, CI-fix replay):** the four oldest rotation pointers plus the two oldest session entries (Latest-released rows re-rebase2 onto 7cc143bd, updated; Latest-released rows: CI fix) — verbatim in `checkpoints/20261130-continuity-rotation-latest-released-rows-rebase3.md`.
- **2026-12-01 — rotated out:** the seven oldest rotation pointers plus the three oldest session entries (Metadata-capture re-rebase2 onto 7cc143bd; Metadata-capture re-rebase onto 15977be4; Live-health re-rebase onto 3f00da53) — verbatim in `checkpoints/20261201-continuity-rotation-metadata-capture-rebase.md`.
## 2026-11-30 - Latest-released rows re-rebase3 onto 317fa455 (live-health gate landed)
- Rebased `app-latest-released-rows` (37933b1b) onto main 317fa455; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the eleven oldest rotation pointers plus the seven oldest session entries rotated verbatim into `20261130-continuity-rotation-latest-released-rows-rebase3.md` (in two rounds: on the log commit and on replaying the CI-fix commit); count claim 258→262 / 255→259 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

## 2026-12-01 - Metadata-capture re-rebase onto e96387a6 (latest-rows gate landed)
- Rebased `dataflag-metadata-capture` (91f027c9) onto main e96387a6; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the seven oldest rotation pointers plus the two oldest session entries (Metadata-capture re-rebase2; Metadata-capture re-rebase onto 15977be4) rotated verbatim into `20261201-continuity-rotation-metadata-capture-rebase.md`; count claim 262→268 / 259→265 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.

