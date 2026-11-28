# CONTINUITY.md rotation (item14 rebase) — 2026-11-29

The oldest session entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim during the rebase of loop-item14-link-scoring onto main b47fc85e,
to bring the index back under its 12,000-byte budget (12,338 bytes after the
rebase, before this rotation). Nothing was reworded. Count claim updated
187→189 / 184→186 dated (+2 rotation notes: the branch's item14 file
and this rebase file).

## 2026-11-28 - Dropgalaxy remap build (dgdrive.pro → dropgalaxy.vip)
- Branch dropgalaxy-remap from main 4d1dbd7 (rebased 02:47). New Fast_Fetch/remap_dropgalaxy.py: host-only rewrite of the 16,028 dgdrive.pro source_url rows to dropgalaxy.vip (final_url too where its own host matches); dry-run default, idempotent, count guard 16028 +/-10%, live-filename refusal; status + cat_links untouched. New test_remap_dropgalaxy.py 11/11 green; CI registration deferred. Full note: checkpoints/20261128-dropgalaxy-remap.md. Push blocked: no workflow scope; UNREGISTERED for now.

## Rotated-out history bullets (verbatim)
- **2026-11-24 → 2026-11-21 — rotated out:** seven session-history bullets (DOC-05, PNL-02/03, INF-05, API-03, API-14, catalog pipeline fixes, 1fichier wiring) — verbatim in `checkpoints/20261127-selfheal-b6-durability.md` (Rotated out section).
- **2026-11-28 — rotated out:** the three oldest session entries (2026-11-26 P2 cast backend; 2026-11-27 self-healing Branch 5 + Branch 6) — verbatim in `checkpoints/20261128-continuity-rotation-hdr-banding.md`.
