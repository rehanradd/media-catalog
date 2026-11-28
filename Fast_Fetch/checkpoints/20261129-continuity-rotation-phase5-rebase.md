# CONTINUITY.md rotation (phase5 rebase) — 2026-11-29

The oldest session entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim during the rebase of loop-phase5-resolver-coverage onto main
d82cfc4f, to bring the index back under its 12,000-byte budget (12,718
bytes after the rebase, before this rotation). Nothing was reworded.
Count claim updated 190→192 / 187→189 dated (+1 census file, +1
rotation note).

## 2026-11-29 - Item 9 P2: interleaved crawl order (80/20)
- P2 (parent decision): INTERLEAVED — per site 80% newest + 20% undated-oldest (NULL/empty lastmod), UNDATED_SHARE = 0.2, short bucket topped up. Fixes lastmod-DESC starvation of 26,845 undated rows (37.6%); undated-first stalls fresh intake ~344 days. Tests 5/5 new, sitemap_parse 30/30, CrawlRetryAccounting 14/14, docs_invariants 22/22.
