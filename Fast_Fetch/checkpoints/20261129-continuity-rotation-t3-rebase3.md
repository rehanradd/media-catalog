# 2026-11-29 — CONTINUITY.md rotation (T3 rebase3 onto e9534420)

During the rebase of `dataflag-t3-dedupe` onto main `e9534420` (item-10 tip + re-pin + Live TV back-button app fix), the entry below was rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to bring the index back under its 12,000-byte budget (11836 bytes after the rebase). The T3 entry stays newest-first in the index. (Count claim updated 202→206 / 199→203 dated: +3 T3 rotation notes the stale claim had missed +1 new rotation note.)

## 2026-11-29 - Backend-loop item 10: catalog drought + /related 503
- Drought OPERATIONAL, no code bug: timers fire, fleet exits 0, autocrawl 4/day OK; sitemaps stale upstream (vegamovies newest lastmod Nov 26; queued newest Nov 24 / Nov 20); crawl 155/cycle + merge (world4ufree 10,384 merged, 0 created) mostly upsert; queue 71,384 at 25/site/cycle. 10xflix 25x HTTP 0 transient. No-versions: 1,240 works + 1,335 posts release-less (0.29%).
- /related fix (viewer.py): two-phase score-then-join (COUNT 0.30 s, score-only 0.37 s, joined page 3.2 s CLI / >10 s live = 503); 2 new tests, test_home_rails 66/66, docs_invariants 22/22; scale check identical on 2,000 posts. Full note: checkpoints/20261129-item10-drought.md.

## Rotated-out history bullets

The three oldest rotation bullets were moved here verbatim, also to hold the byte budget:

- **2026-11-29 — rotated out:** the oldest session entry (item 9 P2: interleaved crawl order) — verbatim in `checkpoints/20261129-continuity-rotation-item14-rebase2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (item 9 triage) — verbatim in `checkpoints/20261129-continuity-rotation-item9-p2.md`.
- **2026-11-29 — rotated out:** the oldest session entry (dropgalaxy remap build) — verbatim in `checkpoints/20261129-continuity-rotation-item9-rebase.md`.
