# 2026-11-30 — CONTINUITY.md rotation (T5 rebase4 onto cb0c7f8d)

During the rebase of `dataflag-t5-poster` onto main `cb0c7f8d` (T3 gate landed + `.deployed_commit` re-pin), the entry below was rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to bring the index back under its 12,000-byte budget (13,798 bytes after the rebase merge, before the rotation). The T3 entry stays newest-first in the index. (Count claim updated 206→211 / 203→208 dated: +4 T5 rotation files the stale claim had missed +1 new rotation note.)

## 2026-11-29 - FLAG 2 / T5 poster re-attach (Masterplan backdrop on 8,558 works)
- Live (read-only, Oracle VM): `7ULXMN...` (MASTERPLAN backdrop, title baked in, 3840x2160) on 8,558 `cat_works` incl. Toy Story 5 (id 69); second backdrop `qsnsKf59...` on 6,673; 7StarHD logo on 4,526. 12,136 posts carry the Masterplan URL across 10 sites; per-work pages name real alternates (Toy Story 5 → desicinemas `kwq3lxPr...`, genuine TS5 art — all images downloaded and looked at). Masterplan itself (id 4017) keeps its own textless poster.
- New `Fast_Fetch/poster_guard.py`: shared-poster detection (threshold 10), logo refusal, per-work re-attach (own pages first — direct + `post_sources` paths, TMDb-hosted wins ties — then TMDb by `tmdb_id`/`imdb_id`, else cleared to NULL, never fabricated) + repair CLI (dry-run default, exact counts, `--limit`). `catalog_v2` projection guard (shared pick re-votes from own pages; logo never a poster) + `backfill_tmdb.plan_post` refuses logo posters.
- Tests: 13 new in `test_backfill_tmdb.py` (50/50), 4 new in `test_catalog_v2.py` (120/120). No new test module, no workflow change. Branch `dataflag-t5-poster` from `d82cfc4f`; NOT gated, NOT landed. Gate-time: run `poster_guard.py --dry-run` on the gate backup first (expect ~19,757 works flagged across the 3 URLs), then `--apply` (+ `--tmdb` for the no-page works); the projection guard stops re-stamping.

## Rotated-out history bullets

The nine oldest rotation bullets were moved here verbatim, also to hold the byte budget: the first four during the replay of the first commit, five more during the replay of the second commit (the CI-fix entry, 728 bytes, needed the room).

- **2026-11-29 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261129-continuity-rotation-item14.md`.
- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 P2) — verbatim in `checkpoints/20261129-continuity-rotation-phase5-rebase.md`.
- **2026-11-29 — rotated out:** the Phase 5 resolver-coverage entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix2.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix round 2 entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-phase5-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-item10-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-29 Phase 5 fix round 4) — verbatim in `checkpoints/20261129-continuity-rotation-item10-rebase2.md`.
