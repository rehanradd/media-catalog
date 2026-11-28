# CONTINUITY.md rotation (item14 rebase onto d82cfc4f) — 2026-11-29

The oldest session entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim during the rebase of loop-item14-link-scoring onto main d82cfc4f,
to bring the index back under its 12,000-byte budget. Nothing was reworded.
Count claim updated 190→193 / 187→190 dated (+1 rotation note: this file).

## 2026-11-29 - Item 9 P2: interleaved crawl order (80/20)
- P2 (parent decision): INTERLEAVED — per site 80% newest + 20% undated-oldest (NULL/empty lastmod), UNDATED_SHARE = 0.2, short bucket topped up. Fixes lastmod-DESC starvation of 26,845 undated rows (37.6%); undated-first stalls fresh intake ~344 days. Tests 5/5 new, sitemap_parse 30/30, CrawlRetryAccounting 14/14, docs_invariants 22/22.

## Rotated-out history bullets (verbatim)
- **2026-11-28 — rotated out:** the two oldest session entries (2026-11-28 HDR banding fix; 2026-11-28 projection reset=False upsert fix) — verbatim in `checkpoints/20261128-continuity-rotation-importer-wiring.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 http_get keep-alive) — verbatim in `checkpoints/20261128-continuity-rotation-probe-schedule.md`.
