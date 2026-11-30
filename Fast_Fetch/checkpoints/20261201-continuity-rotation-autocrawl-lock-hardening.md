# CONTINUITY.md rotation — autocrawl lock hardening (2026-12-01)

The oldest session entry rotated out of `Fast_Fetch/CONTINUITY.md` verbatim while logging the autocrawl lock-hardening branch, to bring the index back under its 12,000-byte budget.

## Rotated out (verbatim)

## 2026-11-30 - Live-health re-rebase onto 3f00da53 (watchdog gate + re-pin landed)
- Rebased `sweep-live-health-art-redirect-20261130` (65a98a6e) onto main 3f00da53; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the seven oldest rotation pointers + the two oldest session entries (Penguin re-rebase; Live-health re-rebase) rotated verbatim into `20261130-continuity-rotation-live-health-rerebase2.md`; count claim 257→258 / 254→255 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
