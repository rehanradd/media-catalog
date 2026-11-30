# 2026-11-30 — CONTINUITY.md rotation (T5-TMDb-fallback build)

During the T5-TMDb-fallback build on branch `dataflag-t5-tmdb-fallback` (from `811f8f0f`), the two oldest session entries below were rotated out of `Fast_Fetch/CONTINUITY.md` verbatim to hold the 12,000-byte budget (11,925 bytes before the rotation, before the new entry). (Count claim updated 211→212 / 208→209 dated: +1 new rotation note.)

## 2026-11-29 - T3: My Penguin Friend dedupe
- Live: 6863 imdb:tt8609660/2024 + 72556 :2024 + 193102 :2026 (URL says 2024; only year_conflict reviews). dataflag-t3-dedupe: misfile fold + remap guard. Tests 48/48 + 119/119. NOT gated; gate applies plan JSON to staging + rollback CSV.

## 2026-11-29 - FLAG 2 / T5 CI fix: a cleared poster still carries a poster dict
- Backend CI 46272059039 failed 2 BrowseTests: the guard cleared no-alternate posters to NULL and `catalog_api._images` emitted `poster: None` against the documented grid shape. Fix: `_images` now falls back to the work's own art handle (`_missing_art_src`, minted as `public_art_value` mints one; the art route 404s it until real art exists) — never a fabricated URL, never a null poster. Backdrops unchanged (a missing backdrop stays absent). New tests in BrowseTests (NULL poster + absolute-handle form). Tests: catalog_api 185, catalog_v2 122, backfill_tmdb 50, redact 127, docs 22, ci_manifest 10. Rebased onto c78072a0; CI re-dispatched.
