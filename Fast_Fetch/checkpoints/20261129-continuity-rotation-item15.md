# CONTINUITY.md rotation (backend-loop item 15, 2026-11-29)

Rotated out of `Fast_Fetch/CONTINUITY.md` verbatim on 2026-11-29 to bring
the index back under its 12,000-byte budget (11,709 bytes before the
pool-rerun entry). Nothing reworded.

## 2026-11-28 - Phase 2 item 8 host verdicts (vikingfile / dropgalaxy / mobilejsr)
- Re-probe ~21:50–22:00 PKT from the Oracle VM (read-only): vikingfile ALIVE (12/12 active URLs 200; plan's "25,622 rows 404" is stale). dropgalaxy ALIVE (200s, 429s, resets from datacenter egress); dgdrive.pro dead everywhere (SERVFAIL) but the same file code returns 200 on dropgalaxy.vip — migration, remap of 16,028 rows owed (separate branch, gate + backup). mobilejsr already fully dead in the table (0 active, 110,092 dead) — no deletion action. NO deletions. Verdicts at checkpoints/20261128-phase2-host-verdicts.md.

## 2026-11-28 - Dropgalaxy remap build (dgdrive.pro → dropgalaxy.vip) — rotated out on 2026-11-29 rebase onto b47fc85e (file over 12,000-byte budget after rebase)
- Branch dropgalaxy-remap from main 4d1dbd7 (rebased 02:47). New Fast_Fetch/remap_dropgalaxy.py: host-only rewrite of the 16,028 dgdrive.pro source_url rows to dropgalaxy.vip (final_url too where its own host matches); dry-run default, idempotent, count guard 16028 +/-10%, live-filename refusal; status + cat_links untouched. New test_remap_dropgalaxy.py 11/11 green; CI registration deferred. Full note: checkpoints/20261128-dropgalaxy-remap.md. Push blocked: no workflow scope; UNREGISTERED for now.
