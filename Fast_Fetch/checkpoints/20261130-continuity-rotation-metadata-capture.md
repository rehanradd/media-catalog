# CONTINUITY.md rotation — metadata-capture lane (2026-11-30)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` during the
`dataflag-metadata-capture` build, to bring the index back under its 12,000-byte
budget. Nothing was reworded.

## Rotated session history

- **2026-11-30 — rotated out:** the seventeen oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-pixeldrain-rebase.md`.

## 2026-11-30 - Embedpk rebase onto e8499be6 (bundled-posters seed landed)
- Rebased `dataflag-embedpk-softdelete` (069afef1) onto main e8499be6; two-commit replay, prep-only, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): count claim 240→243 / 237→240 dated (verified against `ls checkpoints/*.md` minus README; +2 embedpk files from the branch commit +1 new rotation note). The thirteen oldest rotation bullets plus the two oldest session entries rotated verbatim into `20261130-continuity-rotation-embedpk-rebase.md`. No workflow files touched. Fresh CI dispatched on the new tip; gate follows separately.
## 2026-11-30 - Crack-xfs rebase onto 782f5560
- Rebased `loop-crack-xfs-gdtot-photojin` (c05c088d) onto main 782f5560; two-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md`: union of both sides' rotated-out pointers (main's 2 + crack-xfs' 11), count claim 238→240 / 235→237 dated (verified against `ls checkpoints/*.md` minus README). The thirteen rotation bullets plus the oldest session entry rotated verbatim into `20261130-continuity-rotation-crack-xfs-rebase.md`. No workflow files touched. Fresh CI dispatched on the new tip; gate follows separately.
