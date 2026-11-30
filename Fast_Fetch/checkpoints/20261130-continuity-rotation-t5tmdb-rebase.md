# CONTINUITY rotation — t5-tmdb-fallback rebase onto f5822ac0 (2026-11-30)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` during the rebase of
`dataflag-t5-tmdb-fallback` onto main `f5822ac0`, to keep the ledger under
the 12,000-byte / 120-line caps: the ten oldest rotation bullets plus the
two oldest session entries. Nothing reworded or summarized.

## Rotated-out pointers (verbatim)

- **2026-11-30 — rotated out:** the seventeen oldest rotation bullets plus the two oldest session entries — verbatim in `checkpoints/20261130-continuity-rotation-pixeldrain-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-t3-rebase.md`.
- **2026-11-29 — rotated out:** (Item 9 P2) — verbatim in `checkpoints/20261129-continuity-rotation-t3.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix round 4 entry — verbatim in `checkpoints/20261129-continuity-rotation-t3-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 10: catalog drought + /related 503) — verbatim in `checkpoints/20261129-continuity-rotation-t3-rebase3.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-29 Item 9 P2 interleaved crawl order) — verbatim in `checkpoints/20261129-continuity-rotation-t5.md`., together with the seven oldest index bullets below.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-29 backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-t5-rebase.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix round 4 session entry — verbatim in `checkpoints/20261129-continuity-rotation-t5-rebase2.md`.
- **2026-11-30 — rotated out:** the oldest session entry (2026-11-29 FLAG 2 / T5 poster re-attach) — verbatim in `checkpoints/20261130-continuity-rotation-t5-rebase4.md`, together with the nine oldest index bullets below.
- **2026-11-30 — rotated out:** the two oldest session entries (2026-11-29 T3: My Penguin Friend dedupe; 2026-11-29 FLAG 2 / T5 CI fix) — verbatim in `checkpoints/20261130-continuity-rotation-t5tmdb.md`.

## Rotated-out session entries (verbatim)

## 2026-11-30 - Embedpk rebase onto e8499be6 (bundled-posters seed landed)
- Rebased `dataflag-embedpk-softdelete` (069afef1) onto main e8499be6; two-commit replay, prep-only, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): count claim 240→243 / 237→240 dated (verified against `ls checkpoints/*.md` minus README; +2 embedpk files from the branch commit +1 new rotation note). The thirteen oldest rotation bullets plus the two oldest session entries rotated verbatim into `20261130-continuity-rotation-embedpk-rebase.md`. No workflow files touched. Fresh CI dispatched on the new tip; gate follows separately.

## 2026-11-30 - Crack-xfs rebase onto 782f5560
- Rebased `loop-crack-xfs-gdtot-photojin` (c05c088d) onto main 782f5560; two-commit replay, no code changes. Only conflict was `Fast_Fetch/CONTINUITY.md`: union of both sides' rotated-out pointers (main's 2 + crack-xfs' 11), count claim 238→240 / 235→237 dated (verified against `ls checkpoints/*.md` minus README). The thirteen rotation bullets plus the oldest session entry rotated verbatim into `20261130-continuity-rotation-crack-xfs-rebase.md`. No workflow files touched. Fresh CI dispatched on the new tip; gate follows separately.
