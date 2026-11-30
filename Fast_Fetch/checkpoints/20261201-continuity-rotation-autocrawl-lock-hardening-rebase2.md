# Rotated out of Fast_Fetch/CONTINUITY.md — 2026-12-01 (autocrawl lock hardening re-rebase onto 822856fc)

Verbatim rotation: the four rotation pointers plus the three oldest session entries (Bundled-posters re-rebase onto 0bfc617b; Bundled-posters re-rebase onto 956f7ccf; Autocrawl lock hardening re-rebase onto 0bfc617b). Nothing reworded or summarized.

## Rotation pointers

- **2026-12-01 — rotated out:** the seven oldest rotation pointers plus the three oldest session entries (Metadata-capture re-rebase2 onto 7cc143bd; Metadata-capture re-rebase onto 15977be4; Live-health re-rebase onto 3f00da53) — verbatim in `checkpoints/20261201-continuity-rotation-metadata-capture-rebase.md`.
- **2026-12-01 — rotated out:** the two oldest session entries (Live-health re-rebase onto 3f00da53; Latest-released rows re-rebase3 onto 317fa455) — verbatim in `checkpoints/20261201-continuity-rotation-bundledcat-rebase.md`.
- **2026-12-01 — rotated out:** the oldest session entry (Metadata-capture re-rebase onto e96387a6) — verbatim in `checkpoints/20261201-continuity-rotation-bundledcat-rebase2.md`.
- **2026-12-01 — rotated out:** the four oldest rotation pointers plus the two oldest session entries (Latest-released rows re-rebase3 onto 317fa455; Metadata-capture re-rebase onto e96387a6) — verbatim in `checkpoints/20261201-continuity-rotation-autocrawl-rebase.md`.

## Session entries

## 2026-12-01 - Bundled-posters re-rebase onto 0bfc617b (metadata gate landed)
- Rebased `dataflag-bundled-posters-catalog` (bbfe7b99) onto main 0bfc617b; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the three oldest rotation pointers plus the two oldest session entries (Bundled-posters catalog fix; Latest-released rows re-rebase3 onto 317fa455) rotated verbatim into `20261201-continuity-rotation-bundled-posters-rebase.md` (oldest-first; the two 2026-12-01 pointers kept); the bbfe7b99 CI follow-up line joins the bundled-posters entry in that rotation file (it had just been rotated out — re-adding it would push the index over its 12,000-byte budget); count claim 268→271 / 265→268 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
## 2026-12-01 - Bundled-posters re-rebase onto 956f7ccf (pass-4 tip; pass-5 parked)
- Rebased `dataflag-bundled-posters-catalog` (dc2c16da) onto main 956f7ccf; no conflicts. Oldest session entry (Metadata-capture re-rebase onto e96387a6) rotated verbatim into `20261201-continuity-rotation-bundledcat-rebase2.md`; count claim 271→272 / 268→269 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
## 2026-12-01 - Autocrawl lock hardening re-rebase onto 0bfc617b (metadata gate landed)
- Rebased `sweep-autocrawl-lock-hardening` (8de365ef) onto main 0bfc617b; only conflict was `Fast_Fetch/CONTINUITY.md` (log rotation): union of both sides; the four oldest rotation pointers plus the two oldest session entries rotated verbatim into `20261201-continuity-rotation-autocrawl-rebase.md`; count claim 268→270 / 265→267 dated (verified against `ls checkpoints/*.md` minus README). No code changes, no workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately.
