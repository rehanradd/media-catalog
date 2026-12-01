# 2026-12-01 — continuity rotation (backend-play-ranking-merge-fix)

Rotated verbatim out of `Fast_Fetch/CONTINUITY.md` while logging the
backend-play-ranking-merge-fix session (2026-12-01): the oldest session
entry. Nothing reworded or summarized.

## Rotated session entry (verbatim)

## 2026-12-01 - HDTVB remap re-rebase onto 2b7a3c9d (item-10 gate landed)
- Rebased `loop-hdtvb-remap` (6bb6c56d) onto main 2b7a3c9d; one conflict, CONTINUITY.md only (union, no code changes); the five oldest rotation pointers plus the oldest session entry (2026-11-30 HDTVB registry remap) rotated verbatim into `20261201-continuity-rotation-hdtvb-rebase2.md`, then the oldest remaining entry rotated into `20261201-continuity-rotation-hdtvb-rebase3.md` while logging; count claim 280→285 / 277→282 dated (verified against `ls checkpoints/*.md` minus README). Local: resolver 97 OK, hdtvb-import 15 OK, current-hosts 91 OK, manifest 10 OK, invariants OK. No workflow files touched. Fresh Backend + Android CI dispatched on the new tip; gate follows separately (data remap NOT run — gated operation).

## Rotated session entry 2 (verbatim)

## 2026-12-01 - Backend play-ranking unify (`backend-play-ranking-unify`, base caa02908)
- One playable verdict (`_link_playable`): group ≤ RESOLVE, state alive, kind not iframe/embed/external/download, ledger id. `play_bundle` top-level reads the tiers; `_AVAIL_COLS` + facets share it (30,796 works flip). /resolve carries `title` + `poster_url` (Q7); pre-warm left out. 9 new tests; local green (196/129/68/131/52/74/6/10/22); test_redact 3 errors pre-existing on base. Sweep: 19 leaks vs base 21, same pre-existing v1 poster-host classes, no new leak. Poster dry-runs: repair flags neither work; backfill would stamp metahub poster on 159084; AVENGERS ambiguous — human check owed. No data applies, no workflow files; CI dispatched, gate follows.
