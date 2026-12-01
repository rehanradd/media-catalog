# 2026-12-01 — CONTINUITY.md rotation (bundled-posters re-rebase onto 956f7ccf)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim during the re-rebase of dataflag-bundled-posters-catalog onto main 956f7ccf (pass-4 tip; pass-5 app branch parked), to bring the index back under its 12,000-byte budget. Nothing was reworded or summarized.

## Rotated-out session entries (verbatim)

## 2026-12-01 - Metadata-capture re-rebase onto e96387a6 (latest-rows gate landed)
- Rebased `dataflag-metadata-capture` (91f027c9) onto main e96387a6; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the seven oldest rotation pointers plus the two oldest session entries (Metadata-capture re-rebase2; Metadata-capture re-rebase onto 15977be4) rotated verbatim into `20261201-continuity-rotation-metadata-capture-rebase.md`; count claim 262→268 / 259→265 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
