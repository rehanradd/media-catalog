# 2026-12-11 — Shared-poster v1 guard + phantom-episode reconciliation

Branch `fix/poster-episode-data-3413` from main `b03ce7d7`. Not merged, not
deployed, live DB untouched (read-only scale counts only).

## Defect 1 — wrong poster_url on /api/v1/posts

Root cause: the T5 shared-poster guard lives in the projection
(`catalog_v2._guard_shared_posters`), so `cat_works` is clean (Masterplan
backdrop on 0 works live), but `/api/v1/posts` serves `posts.poster_url`
directly via `viewer._art_pair` with no guard. Live scale (read-only,
2026-12-11): Masterplan backdrop on 12,135 posts / 12,106 canonical keys;
94 poster URLs shared by >=10 keys, 23,985 keys affected (top 3: Masterplan
12,106, qsnsKf59 backdrop 5,239, 7starhd logo 4,814). `cat_works` shared
>=10: one URL, 10 works.

Fix: `poster_guard.blocked_poster_urls` (distinct-work count, page-batched,
fail-open) + `viewer._art_pair` suppresses shared/logo posters on every v1
surface; covering index `idx_posts_poster_url (poster_url, canonical_key)`
in `fast_fetch.init_db`; projection refresh replaces a stored shared/logo
`cat_works` poster instead of keeping it under fill-only-empty COALESCE.

## Defect 2 — Peaky Blinders inflated episode counts

Root cause: resolution-as-range misread ("Episode 01 - 1080p" -> range
"1-108") was parser-fixed 2026-11-30 (`e166d5d8`, in live code), but the
seeded-print dedupe key includes the derived coverage/season/episode_range,
so incremental projection minted a corrected duplicate print and stranded
the phantom print + its 108 episode links forever; pack expansion then
re-linked phantoms via max_known. Live: work 7210 serves 108 episodes per
season (648 total); ranges ending 108/480/720 on 6,209 prints / 232 works;
326 seasons >=100 episodes across 254 works.

Fix: identity-seeded print reclaim (derived fields refresh in place,
episode links rebuilt on derivation change), narrow stale-duplicate prune
(unclaimed seeded print whose stored range is the resolution misread),
orphan-episode prune in `_finalize` before pack expansion. Counters
`stale_prints_pruned` / `episodes_pruned` in the projection summary.

## Tests

4 new tests in `test_catalog_v2.PosterEpisodeData3413Tests` (v1 suppression,
stored-poster refresh, phantom reconciliation, duplicate prune).
`test_catalog_v2` 174 OK locally; Backend CI is the gate.

## Data repair owed (parent, gated — not run here)

- Posts-level poster repair for the 94 shared URLs / 23,985 keys
  (`poster_guard.repair_shared_posters` covers cat_works; posts need the
  `backfill_tmdb --poster-url` re-resolve or a posts-level equivalent).
  Serve guard hides the wrong art meanwhile; it does not restore own art.
- One incremental re-projection after deploy reconciles phantom prints/
  episodes via the new code; verify counts (stale_prints_pruned,
  episodes_pruned) against a backup first. Immediate alternative:
  generalise `repair_penguin_episodes.py` beyond work 4179.

Rotated out of CONTINUITY.md to stay under its byte budget, verbatim:
- **2026-12-10 — rotated out:** the Phase C movies4u harvest-prep entry — verbatim in `checkpoints/20261210-continuity-rotation-adult-markers.md`.
