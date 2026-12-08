# Play 409 while prepare serves 1080p — the merged ladder crowned a known-dead winner (2026-12-08)

## What failed (live, confirmed 11:00–11:01 PKT 8 Dec)

- Inception work 11416: `/api/v2/download/prepare` returns **1080p**
  (release 2094683) + 480p, but `/api/v2/play` returns **409
  `no_playable_source`** 3/3 (audit) and 2/2 (parent firsthand):
  "2 playable ranks known-dead; every candidate carries a fresh
  negative-cache failure and no banked resolution exists to serve."
  Tried: dl link 9575549 and dl link 9575551, both
  `all_siblings_negative_cached`, candidate_count 1.
- FD work 9921: prepare returns 1080p + 720p + 480p, but `/play`
  returns ok=true with **720p** (release 2094645) instead of 1080p.
  Not the auto-default: the server-side walk fell to 720p because no
  1080p print held an unfailed playable copy.

## Diagnosis (read-only lane 9a4d37d7, 11:10 PKT 8 Dec)

- Prepare live-resolves links and serves download qualities; play
  never live-resolves (routing endpoint, 2 s budget) — it only
  consults static classification + the negative cache + banked rows.
- The walk DOES find a playable, unfailed print: Inception print
  2094686 (1080p, score 445) has one link, themoviebox 9575587
  (cloud_page, `resolve_required`, state `unchecked`, ledger
  12101443, **no negative-cache failure**). Named-print play of
  2094686 returns `playable: True` (verified live). So
  `_play_first_playable` (`api_v2.py:3319`) accepts it as
  `first_acceptable`.
- The merged ladder discards the walk's pick: `route_play` replaces
  the bundle's tiers with `_merged_play_ladder` (`api_v2.py:3588` →
  `catalog_api.merged_ladder_for_prints`, `catalog_api.py:2614`),
  built from all 5 candidate prints. The per-band winner is chosen
  by static rank/score (`tiers.for_release` / `tiers.merge`) and
  **never consults the negative cache**. The 1080p winner becomes
  2094682's dl link 9575549 (higher rank); the 720p winner becomes
  2094684's dl link 9575551.
- The press check only validates winners: `_press_has_live_tier`
  (`api_v2.py:3641`) checks only each tier's winner link's release
  for an unfailed candidate or a servable banked row — never a
  tier's `backup_handles`. Both winners' releases (2094682, 2094684)
  are known-dead, so it returns False → press-honest-409
  (`api_v2.py:5001-5010`).
- The other prints cannot save it: 2094682 (1080p, best, score 605)
  has only dl 9575549 + gofile 9575550, both failed ~00:17 PKT at
  resolver v18 (current), inside the 12 h TTL; 2094683 is a 2160p/4K
  print whose only link is download-only; 2094685 is download-only;
  2094684 (720p) is freshly failed or dead. No `resolved_cache`
  (banked) rows exist for any of Inception's links.
- Negative-cache expiry: Inception dl/gofile links expire **12:17
  PKT** (12 h after 00:17); FD kmhd expires **15:46 PKT**; FD
  fzcdn ~19:24 PKT. The 409 self-heals at 12:17 PKT, but the bug
  recurs on the next fresh failure — the ladder must stop crowning
  known-dead winners.

## Fix (branch `fix/play-ladder-negative-cache`)

- `catalog_api._repair_dead_ladder_winners` (new, `catalog_api.py`):
  runs on the merged tiers after `tiers.merge` and before the
  annotate loop that pops `backups` into `backup_handles`. A tier
  whose winner is known-dead — a fresh failure at the current
  resolver version, the same law
  `api_v2._release_has_unfailed_candidate` applies (no record /
  expired / older resolver = unfailed; no ledger id = unfailed,
  fail-open) — hands its crown to the best-scoring unfailed backup
  in the same band, and the backups re-order so known-dead copies
  sort last (the same "known-dead last" order `play_bundle` uses
  for its failover list). A tier with no unfailed backup is left
  exactly as it is — the band really is dead, and the 409 stays
  honest. `playable`/`mode` never change: a play tier's backups are
  already playable-only.
- Why here and not in `tiers`: the ladder functions are pure and
  static (they rank projected link dicts with no database behind
  them); the negative cache lives in the ledger
  (`download_sources.last_failed_at` / `failure_resolver_v`), which
  only this module's connection can read. v1's `_option_groups`
  calls `tiers` directly and is intentionally untouched: the v2
  merged ladder (play + detail Quality Sheet) is the surface this
  repairs. `fast_fetch` is imported lazily inside the helper (the
  same pattern as `api_v2`), so `catalog_api` still has no
  module-level resolver import.
- New fixture "Ladder Twins" (`test_api_v2.py` `build_corpus`):
  two 1080p prints — the named print's probed-active copies
  (LT-CDN, LT-CDN2) outscore the sibling's unprobed copy
  (LT-SIBLING), mirroring live 2094682 (605) vs 2094686 (445).
- New regression tests (`test_api_v2.py`,
  `V2PlayMergedTiersTests`):
  `test_merged_ladder_promotes_an_unfailed_copy_over_a_cache_failed_winner`
  — mark LT-CDN + LT-CDN2 failed, POST /play by work id: 200, the
  walk's print is the sibling, the 1080p tier's winner is the
  LT-SIBLING link, auto is 1080p, and the dead links are demoted to
  `backup_handles`, not discarded. Fails without the fix (409
  `no_playable_source`, tried LT-CDN — the exact Inception shape).
  `test_merged_ladder_keeps_a_dead_winner_when_nothing_is_unfailed`
  — mark all three failed: 409, the band really is dead.

## Verification

- New tests: pass with the fix; the promotion test fails without
  it (409, verified by stashing `catalog_api.py` only).
- Full `test_api_v2.py`: **176 tests, all green** (was 174 + 2 new).
  The new "Ladder Twins" fixture moved two census counts the
  suite pins: `test_every_coverage_number_adds_up` (works 11→12,
  prints 17→19, links 23→26; probes total 4→5, ok 2→3, resumable
  1→2, avg speed 36.0→38.0) and
  `test_manifest_publishes_the_contract_it_keeps` (works 11→12) —
  both updated, "the census must move with the corpus".
- `test_docs_invariants.py`: green (count updated 339 → 340).
- Live-play proof owed after CI (Inception + FD must return 200 on
  /play with the unfailed print, not 409/720p).
