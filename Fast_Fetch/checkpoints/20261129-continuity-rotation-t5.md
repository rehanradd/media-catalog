# CONTINUITY.md rotation — T5 poster lane (2026-11-29)

The oldest session entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim on 2026-11-29 to make room for the FLAG 2 / T5 poster re-attach
entry (CONTINUITY.md was at 11,984 / 12,000 bytes). Nothing was reworded
or summarized.

## 2026-11-29 - Item 9 P2: interleaved crawl order (80/20)
- P2 (parent decision): INTERLEAVED — per site 80% newest + 20% undated-oldest (NULL/empty lastmod), UNDATED_SHARE = 0.2, short bucket topped up. Fixes lastmod-DESC starvation of 26,845 undated rows (37.6%); undated-first stalls fresh intake ~344 days. Tests 5/5 new, sitemap_parse 30/30, CrawlRetryAccounting 14/14, docs_invariants 22/22.

## Also rotated out — seven oldest index bullets

The byte budget (12,000) needed more room than the one session entry freed, so the
seven oldest bullets of the "Rotated session history" list above were moved here
verbatim. They stay indexed in `checkpoints/README.md`, which is the complete index.

- **2026-11-24 → 2026-11-21 — rotated out:** seven session-history bullets (DOC-05, PNL-02/03, INF-05, API-03, API-14, catalog pipeline fixes, 1fichier wiring) — verbatim in `checkpoints/20261127-selfheal-b6-durability.md` (Rotated out section).
- **2026-11-28 — rotated out:** the three oldest session entries (2026-11-26 P2 cast backend; 2026-11-27 self-healing Branch 5 + Branch 6) — verbatim in `checkpoints/20261128-continuity-rotation-hdr-banding.md`.
- **2026-11-28 — rotated out:** the two oldest session entries (2026-11-28 HDR banding fix; 2026-11-28 projection reset=False upsert fix) — verbatim in `checkpoints/20261128-continuity-rotation-importer-wiring.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 http_get keep-alive) — verbatim in `checkpoints/20261128-continuity-rotation-probe-schedule.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 importer domain-resolver wiring) — verbatim in `checkpoints/20261128-continuity-rotation-sweep-hardening.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 probe schedule + domain map) — verbatim in `checkpoints/20261128-continuity-rotation-dead-host-rebase.md`.
- **2026-11-28 — rotated out:** the oldest session entry (2026-11-28 sweep-load hardening) — verbatim in `checkpoints/20261128-continuity-rotation-phase2-host-verdicts.md`.
