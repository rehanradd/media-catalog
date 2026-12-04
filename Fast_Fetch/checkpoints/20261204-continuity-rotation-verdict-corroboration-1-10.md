# Continuity rotation — Poster-guard + oldest pointers (2026-12-04)

Rotated verbatim from `Fast_Fetch/CONTINUITY.md` while logging the 1-10 verdict-state corroboration build, to keep that file under its 12,000-byte cap. Nothing was reworded or summarized.

## 2026-12-04 - Poster-guard bracket URLs (backend-poster-guard-bracket-urls, unlanded)
- Projection died 2026-12-04 with `ValueError: Invalid IPv6 URL` at `poster_guard.is_logo_poster`: post 60598's poster_url is a percent-encoded title string with no "/" after the scheme, so its brackets land in the netloc and `urlparse` refuses it. Only 1 of the 8 bracket rows raises; the 7 mp4moviez covers carry brackets in the path and parse fine.
- Fix: `_safe_urlparse` helper (None on ValueError); all three pure-URL helpers total — `is_logo_poster` False, `is_usable_poster` False (parses itself, so a title string starting `http://` is never voted a poster), `is_tmdb_hosted` False on unparseable input.
- Tests: 4 new in `test_backfill_tmdb.py` (PosterGuardTests): exact live 60598 URL + bracket-host/unclosed/bad-IPv6 shapes, path-bracket poster still usable, rank survives unparseable candidate, candidates skip unparseable poster. Tests fail pre-fix with the exact crash signature. Local: test_backfill_tmdb 100/100, test_docs_invariants 22/22.
- Backend CI pending on the exact tip. Do NOT merge - parent gates.

## Rotated-out pointers (verbatim)

- **2026-12-04 — rotated out:** the oldest session entry (Press-rank-1-19) — verbatim in `checkpoints/20261204-continuity-rotation-stream-nonmedia-1-16.md`.
- **2026-12-04 — rotated out:** the oldest session entry (Stream-nonmedia-1-16) — verbatim in `checkpoints/20261204-continuity-rotation-verify-fold-subset.md`.
- **2026-12-04 — rotated out:** the oldest session entry (Stream-nonmedia-1-16) — verbatim in `checkpoints/20261204-continuity-rotation-projector-prune.md`.
