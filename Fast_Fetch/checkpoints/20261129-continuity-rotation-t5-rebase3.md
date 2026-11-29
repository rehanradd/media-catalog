# CONTINUITY.md rotation — T5 poster lane rebase onto e9534420 (2026-11-29)

The backend-loop item 10 session entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim on 2026-11-29 during the rebase onto main `e9534420` (item-10 landing + Live TV
back-button fix), to make room for the FLAG 2 / T5 poster re-attach entry.
Nothing was reworded or summarized.

## 2026-11-29 - Backend-loop item 10: catalog drought + /related 503
- Drought OPERATIONAL, no code bug: timers fire, fleet exits 0, autocrawl 4/day OK; sitemaps stale upstream (vegamovies newest lastmod Nov 26; queued newest Nov 24 / Nov 20); crawl 155/cycle + merge (world4ufree 10,384 merged, 0 created) mostly upsert; queue 71,384 at 25/site/cycle. 10xflix 25x HTTP 0 transient. No-versions: 1,240 works + 1,335 posts release-less (0.29%).
- /related fix (viewer.py): two-phase score-then-join (COUNT 0.30 s, score-only 0.37 s, joined page 3.2 s CLI / >10 s live = 503); 2 new tests, test_home_rails 66/66, docs_invariants 22/22; scale check identical on 2,000 posts. Full note: checkpoints/20261129-item10-drought.md.

## Also rotated out — 9 oldest index bullets

The byte budget (12,000) needed more room than the one session entry freed, so the
9 oldest bullets of the "Rotated session history" list were moved here
verbatim. They stay indexed in `checkpoints/README.md`, which is the complete index.

- **2026-11-29 — rotated out:** the oldest session entry (item 9 triage) — verbatim in `checkpoints/20261129-continuity-rotation-item9-p2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item9-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-28 Phase 2 item 8 host verdicts) — verbatim in `checkpoints/20261129-continuity-rotation-item14.md`.
- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 P2) — verbatim in `checkpoints/20261129-continuity-rotation-phase5-rebase.md`.
- **2026-11-29 — rotated out:** the Phase 5 resolver-coverage entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix2.md`.
- **2026-11-29 — rotated out:** the Phase 5 fix round 2 entry — verbatim in `checkpoints/20261129-continuity-rotation-phase5-fix2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-phase5-rebase2.md`.

## Also rotated out — two more oldest index bullets (CI-fix entry)

Room was needed for the T5 CI-fix session entry, so two more of the
oldest bullets were moved here verbatim.

- **2026-11-29 — rotated out:** the oldest session entry (backend-loop item 14: link-scoring flaws) — verbatim in `checkpoints/20261129-continuity-rotation-item10-rebase.md`.
- **2026-11-29 — rotated out:** the oldest session entry (2026-11-29 Phase 5 fix round 4) — verbatim in `checkpoints/20261129-continuity-rotation-item10-rebase2.md`.
