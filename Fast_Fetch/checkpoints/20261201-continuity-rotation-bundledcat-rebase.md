# 2026-12-01 continuity rotation — bundled-posters rebase

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` during the bundled-posters
catalog rebase onto e96387a6 (byte budget), to make room for the bundled-posters
section plus the CI follow-up line.

## 2026-11-30 - Live-health re-rebase onto 3f00da53 (watchdog gate + re-pin landed)
- Rebased `sweep-live-health-art-redirect-20261130` (65a98a6e) onto main 3f00da53; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the seven oldest rotation pointers + the two oldest session entries (Penguin re-rebase; Live-health re-rebase) rotated verbatim into `20261130-continuity-rotation-live-health-rerebase2.md`; count claim 257→258 / 254→255 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.


## 2026-11-30 - Latest-released rows re-rebase3 onto 317fa455 (live-health gate landed)
- Rebased `app-latest-released-rows` (37933b1b) onto main 317fa455; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the eleven oldest rotation pointers plus the seven oldest session entries rotated verbatim into `20261130-continuity-rotation-latest-released-rows-rebase3.md` (in two rounds: on the log commit and on replaying the CI-fix commit); count claim 258→262 / 255→259 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
