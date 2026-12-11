# 2026-12-11 — Pack-linked phantom episodes + poster-only posts repair

Branch `fix/pack-phantom-poster-repair` from main `6c4b58d4`. Not merged,
not deployed, live DB untouched. Follow-up to
`20261211-poster-episode-data-3413.md` after the parent's dry-run on a
backup copy.

## Dry-run evidence (parent, 2026-12-11)

Deployed code pruned stale_prints 6,204 / episodes 5,417; exact phantom
ranges 1-108/1-480/1-720 went 742 prints → 0. But Peaky Blinders
(work 7210) only went 648 → 444 episodes: S3/S4 fixed 108→6, while
S1/S2/S5/S6 stayed 108. Those seasons carry a surviving empty-range
`season_pack` print (S1:6, S2:5, S5:6, S6:1 pack prints; S3/S4:0)
whose episode-links cover all 108 phantom episodes, so the orphan
prune kept them and pack expansion `max_known=108` preserved the span.

Poster data: 94 blocked shared poster URLs in posts, 24,112 affected
posts, 23,904 distinct canonical keys; 1,943 keys have own art on
another post; 4,086 affected posts adult-flagged (skip); non-adult
candidates 20,026 posts / 19,836 keys. Serve guard already hides the
wrong art; `backfill_tmdb --force` rejected (overwrites
genres/synopsis/year/rating/backdrop — site metadata is primary).

## Fix 1 — pack-linked phantom prune (`catalog_v2.py`)

`_prune_pack_phantom_links` runs in `_finalize` before the orphan
prune: a season whose highest episode is exactly a resolution-misread
span (108/480/720) and whose proven span is shorter loses pack
episode-links beyond the proven span; the orphan prune then deletes
the phantom episodes. Proven span (`_trusted_season_span`) = highest
episode covered by non-pack prints, or a pack label's explicit span
hint (`EP(01-24)`/`24EP`), whichever is larger — pack links never
prove their own span. `_expand_season_packs` caps a phantom
`max_known` at the proven span so expansion cannot re-link/re-create
phantoms. Narrow: legit 108-episode season with per-episode prints
proves 108 (untouched); legit 120-episode season is not a phantom
span; pack-only season with no per-episode evidence proves nothing
and keeps its links. Counter `pack_phantom_links_pruned` in the
projection summary.

Expected on live re-projection: Peaky 444 → 36 (S1/S2/S5/S6 108→6,
assuming 6 proven per season), seasons ≥100 drop further.

## Fix 2 — poster-only posts repair (`repair_posts_posters.py`)

New CLI, dry-run by default. Blocked set = poster URLs shared by ≥10
distinct canonical keys in posts (or explicit `--url`). Per non-adult
affected post: (1) own art from a sibling post of the same
canonical_key (majority vote, non-blocked, non-logo); (2) keyless
Cinemeta by imdb_id else guarded title+year (≤10 req/s, poster field
only — Cinemeta is IMDb-keyed so tmdb_id alone goes through
title+year); (3) NULL. Adult-flagged posts skipped + counted. Writes
ONLY `poster_url` (not even `updated_at`), pre-conditioned on the old
blocked value. Resolver transport error leaves the row untouched
(`errors`) for retry. `--limit`/`--after-id` resumable, summary prints
exact outcome counts + `last_id`. `--no-cinemeta` for own-art+NULL.

## Tests

- `test_catalog_v2.PosterEpisodeData3413Tests` +4: pack-linked phantom
  108→6 (links + episodes pruned 102), legit pack 1-24 unchanged,
  legit 120-episode season + pack unchanged, pack-only 108EP hint
  unchanged.
- New `test_repair_posts_posters.py` (8 tests, in Backend CI): own-art
  copy, Cinemeta poster-only write (all other columns byte-identical),
  no-match → NULL, adult skip, dry-run exact counts + zero writes,
  distinct-key blocked detection, limit/after-id resume, resolver
  error leaves row untouched.

## Parent commands (gated — not run here)

    python3 -S Fast_Fetch/repair_posts_posters.py --db <catalog.db> --dry-run
    python3 -S Fast_Fetch/repair_posts_posters.py --db <catalog.db> --apply
    # then one incremental re-projection (reset=False) after deploy

Rotated out of CONTINUITY.md to stay under its byte budget, verbatim:
- **2026-12-10:** Vidmoly service-label fallback — `transcribe()` falls back to the URL host when the label is generic ("embed"): a banked vidmoly URL now transcribes to a vidmoly recipe; non-vidmoly "embed" links still return None. Zero DB writes; host-first order per `host_classifier`. 3 new tests, `test_recipe_engine.py` 62→65 OK. Branch `fix/vidmoly-service-label`.
