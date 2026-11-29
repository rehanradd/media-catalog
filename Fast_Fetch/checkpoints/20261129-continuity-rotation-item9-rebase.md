# CONTINUITY.md rotation (item9 rebase) — 2026-11-29

The oldest session entry was rotated out of `Fast_Fetch/CONTINUITY.md`
verbatim during the rebase of loop-item9-sitemap-parse onto main b47fc85e,
to bring the index back under its 12,000-byte budget (12,746 bytes after the
rebase, before this rotation). Nothing was reworded. Count claim updated
188→191 / 185→188 dated (+1 rotation note).

## 2026-11-28 - Dropgalaxy remap build (dgdrive.pro → dropgalaxy.vip)
- Branch dropgalaxy-remap from main 4d1dbd7 (rebased 02:47). New Fast_Fetch/remap_dropgalaxy.py: host-only rewrite of the 16,028 dgdrive.pro source_url rows to dropgalaxy.vip (final_url too where its own host matches); dry-run default, idempotent, count guard 16028 +/-10%, live-filename refusal; status + cat_links untouched. New test_remap_dropgalaxy.py 11/11 green; CI registration deferred. Full note: checkpoints/20261128-dropgalaxy-remap.md. Push blocked: no workflow scope; UNREGISTERED for now.
