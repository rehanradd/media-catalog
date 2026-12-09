# Multimovies UI/UX top-10 copy — Android app (9 Dec 2026)

Branch: `fix/multimovies-uiux-top10`, from main `6496fba5`. Parent merges; this lane
does not merge. Sources: `~/workspace/multimovies-ui-ux-analysis-20261209.md` (Lane D,
top-10 in §10) + `~/workspace/multimovies-double-verify-20261209.md` §5, which
corrects one premise: the Play button is 12×28px padding, radius 12px, white bg,
15px/800 — the corrected measurements are what was built.

## Per-item disposition

1. **Pre-resolve at detail-load** — VERIFIED PRESENT, no change.
   `DetailPreResolve.kt` (`bestPrintOf`, `bestPlayablePrintOf`, 120 s fresh window,
   3 s Wi-Fi-only byte seed); `DetailViewModel.preresolveTopLink()` runs on detail load.
2. **Lazy playback (player mounts empty)** — VERIFIED PRESENT IN ADAPTED FORM, no change.
   No media item is set until Play; pre-resolve is metadata-only; player pre-warm
   binds the service / builds ExoPlayer but never plays anything. Noted deviation:
   the 3 s-linger Wi-Fi byte seed downloads up to an 8 MiB ahead-window before Play.
3. **Poster-first rails (scroll-snap, no titles under posters, gold rating pill)** —
   BUILT. Home rails now pass `posterOnly = true` to `PosterCard` (no title/meta row,
   gold `★ <rating>` pill top-left, paint-only); `MediaRail` snaps via
   `rememberSnapFlingBehavior`. Rail width stays 100dp (one fixed poster-card size,
   deliberate) — on a 360dp phone that already shows ~2.9 cards with a peek of the
   next. My List strip and search grids keep their text rows.
4. **White Play + 4 glass circle actions** — BUILT (adapted) + 2 sub-parts BLOCKED.
   Play is white bg / black text, 12dp vertical / 28dp horizontal padding, 12dp
   radius, 15sp ExtraBold, 48dp height floor kept. Top-bar targets are 44dp glass
   discs (white 10% bg, 1dp white 12% border); Follow circle added for series only
   (bell icon, jade when followed, `viewModel::toggleFollow`). Actions stay in the
   top bar (Dec 2026 "Spacious pass"), not duplicated under Play.
   - BLOCKED — Playlist circle: this app has no Playlist feature.
   - BLOCKED — Watched circle: no title-level Watched toggle exists (watched state
     is per-episode progress). Favorite == My List here (same toggle), so no
     duplicate circle was added.
5. **Server chips with live-dot + active glow** — BUILT (adapted). The app has no
   server chips (chip rail deliberately removed Nov 2026); the live-dot + active-glow
   treatment went on the actual selection surface, the quality sheet rows
   (`DetailQualityRowView`): the recommended row (which IS the current selection)
   gets a 1dp jade border, 8dp elevation and an 8dp green live dot (`#00E676`).
   Row shape 16dp → 8dp. Accent is jade, never red (brand rule).
6. **Remembered server + resume** — BUILT (adapted). Resume already existed. The app
   has no hostname on a link, so the remembered unit is the PRINT that actually
   played (releaseId + streamId + band), stored per work in DataStore
   (`PreferredPrintStore`, `preferred_prints`, SHA-256 workRef key, 100-entry cap)
   and preferred in pre-resolve and Play when still in the layout, playable, and
   not VIP-locked for a free viewer (`preferredPrintOf` in `DetailPreResolve.kt`).
7. **250ms debounced live search with abort + instant feedback + Smart suggestions +
   Surprise me** — BUILT (Surprise me + "Searching…" added). Debounce already
   existed at 150ms (faster than the reference 250ms; kept, not regressed), abort
   on keystroke already existed, instant local rows already existed, smart
   suggestions already existed. Added: `surprisePick()` in `SearchViewModel` (from
   already-loaded Trending + For you; no discover endpoint exists in this app) and
   a "Surprise me" button on the search discovery page, plus a real "Searching…"
   line above the search results skeleton.
8. **Hero: 3 s auto-rotate, pause conditions, preload active+next** — BUILT (interval
   changed 8 s → 3 s in all layers: `HeroCarousel.AUTO_ADVANCE_MS`, `HomeScreen` /
   `HomeContent` defaults, `VipRemoteConfig.heroIntervalS` default, server-settings
   theme fallback). Pause conditions already existed (reduceMotion, drag restarts
   the full interval, scroll-in-progress). Preload already warms the next TWO slides
   (superset; kept). Autoplay stays operator-gated via remote config; not changed.
   Off-screen pause: LazyColumn disposes the hero when scrolled off; a
   partially-visible hero keeps rotating (noted limitation).
9. **Blurred ambient backdrop on detail pages** — BUILT (within the hero box). A
   second `CatalogImage` of the same poster, blurred 24dp and scaled 1.15× behind
   the sharp 16:9 image with a black 65% veil, inside `DetailHeroSection`. A
   full-page fixed backdrop cannot be done in a LazyColumn page without
   restructuring; the blurred layer fills the hero box (visible as the ambient band
   behind the title block on narrow phones). The subject is a static image, so
   blurring the image itself is honest (no live-video backdrop blur is claimed).
10. **Mobile bottom nav (≤700px, pill active state, safe-area)** — VERIFIED PRESENT,
    no change. `NavGraph.kt` `RaddBottomBar` (64dp), `BottomNavTab` 56×32 spring pill
    + filled icon on select, labels ≥10sp, safe-area via Scaffold + nav-bars inset,
    1dp specular top edge. Tab set is this app's locked IA (Home · Search ·
    Downloads · Profile) — 4 tabs, not the reference site's 5; deliberately unchanged.

## Files changed (12 modified + 3 new)

- `App/app/src/main/kotlin/com/raddstream/app/viewmodel/DetailPreResolve.kt` —
  `RememberedPrint` + pure `preferredPrintOf`.
- `App/app/src/main/kotlin/com/raddstream/app/data/PreferredPrintStore.kt` (NEW) —
  DataStore store + pure format/parse/prune helpers, modelled on
  `LocalResumeRepository`.
- `App/app/src/main/kotlin/com/raddstream/app/viewmodel/DetailViewModel.kt` —
  reads the remembered print on load, prefers it in pre-resolve and Play, records
  the played print on all play-launch paths. Constructor param defaults to null so
  existing tests compile.
- `App/app/src/main/kotlin/com/raddstream/app/ui/components/PosterCard.kt` —
  `posterOnly` flag + gold rating pill.
- `App/app/src/main/kotlin/com/raddstream/app/ui/screens/HomeScreen.kt` — home rails
  `posterOnly = true`; hero interval 8 s → 3 s.
- `App/app/src/main/kotlin/com/raddstream/app/ui/components/HeroCarousel.kt` —
  `AUTO_ADVANCE_MS` 8 s → 3 s.
- `App/app/src/main/kotlin/com/raddstream/app/network/models/VipRemoteConfig.kt` —
  `heroIntervalS` default 8 → 3.
- `App/app/src/main/kotlin/com/raddstream/app/data/ServerSettingsRepository.kt` —
  theme fallback 8 → 3.
- `App/app/src/main/kotlin/com/raddstream/app/ui/components/CommonUi.kt` — rail
  scroll-snap; "Searching…" line in `SearchResultsSkeleton`.
- `App/app/src/main/kotlin/com/raddstream/app/ui/screens/DetailScreen.kt` — white
  Play, glass top-bar targets + Follow circle (series only), quality-row live-dot /
  glow, ambient blurred hero backdrop.
- `App/app/src/main/kotlin/com/raddstream/app/viewmodel/SearchViewModel.kt` —
  `surprisePick()` + pure `surprisePickFrom`.
- `App/app/src/main/kotlin/com/raddstream/app/ui/screens/SearchScreen.kt` —
  "Surprise me" button wired to `viewModel.surprisePick()`.

Tests added: 6 `preferredPrintOf` cases in `PreResolveTest.kt`; new
`PreferredPrintStoreTest.kt` (format/parse round-trip, rejections, key stability,
prune); new `SurprisePickTest.kt` (empty pool, single item, seeded determinism,
seeded coverage). No Fast_Fetch code touched (docs only, this file + README +
CONTINUITY count claim).

## Verification

- `python3 -S Fast_Fetch/test_docs_invariants.py`: 22 tests OK (before and after
  the doc edits on this branch).
- Local Android unit tests were NOT run: the standing owner order (App/AGENTS.md
  §1a) forbids any agent on this VM from running `./gradlew` — every APK build and
  test run happens on GitHub Actions. That conflicts with the task's "run the
  relevant local test suite(s)" instruction; the owner order outranks it. Android
  CI (workflow 398476977) is the gate: it runs assembleDebug + testDebugUnitTest +
  lintDebug plus an explicit Paparazzi verify gate. Static checks done locally
  instead: brace/paren balance delta vs HEAD is 0 on every touched Kotlin file
  (including the 3 new files), and no forbidden claim from the task list appears
  in the diff.
- One self-caught fix during review: an early edit duplicated the `userScrollEnabled`
  line inside `SearchResultsSkeleton`; found in the diff review and removed before
  committing (balance check confirms it).

## Paparazzi goldens expected to change (do NOT refresh silently)

Android CI's explicit Paparazzi verify gate will go red on these legitimately
changed goldens until the parent orders a record run (`paparazzi.yml` records only
on `paparazzi-*` branches):

- Home rails (poster-only, no titles): home goldens rendering `HomeRailSection` /
  `HomeContent`.
- Detail hero: white Play button, glass top-bar targets, ambient blurred backdrop,
  Follow circle on series.
- Detail quality sheet rows: recommended row border/glow/dot + 8dp radius.
- Search discovery: "Surprise me" button when trending/recommended are non-empty.
- Search results skeleton: "Searching…" line.
- Unchanged: standalone `PosterCard` goldens (`posterOnly` defaults false);
  `HeroCarouselTest` (pins `shouldAdvanceHero` with literal intervals, not the
  constant); `ScreenSnapshotTest.posterCards()` / `heroIsCleanArtworkWithDots()`
  (static).

## CI

- Android CI (workflow 398476977) dispatched on the exact tip; run ID + conclusion
  in the parent report. Backend CI not dispatched (no Fast_Fetch code touched).

## CI fix rounds (same branch, after the first push)

- Round 1 — Android CI run 48206698810 FAILED `:app:compileDebugKotlin` (4 errors):
  `internal data class RememberedPrint` exposed by `PreferredPrintStore`'s public
  helpers. Fix (commit 88636a66): `RememberedPrint` is now public. Backend CI run
  48206683705 on the same push was SUCCESS.
- Round 2 — Android CI run 48208648481 FAILED `:app:testDebugUnitTest` (4 of 3,938):
  `BrandDriftTest` (raw `Color(0xFF00E676)` in DetailScreen; raw `10.sp` / `15.sp`
  in PosterCard / DetailScreen), `HomeSpacingTokenTest` (raw `5.dp` / `7.dp, 3.dp`
  in the rating pill), `VipRemoteConfigTest` (default interval now 3, not 8).
  Fixes: live dot uses the `RaddSuccess` token; sizes use `brandSp(10)` /
  `brandSp(15)`; the pill's reference badge geometry (5dp radius, 7x3dp padding)
  is marked `// token-exempt:` with reason, the mechanism the test itself
  sanctions; the defaults test now expects 3. Ratchet scans re-run locally over
  the touched files: 0 `Color(0x` and 0 raw `.sp` remain.

- Round 3 — Android CI run 48212105399 (rebased tip e23f27e2) FAILED
  `:app:testDebugUnitTest` on exactly 1 of 3,938 tests:
  `TypeScaleTest.noOffScaleBrandSpSizes` — `brandSp(15)` is not on the M3
  scale (13/15/18 banned; use 12/14/16). Fix (commit cd9c0a31): the Play
  label uses on-scale `brandSp(14)`; the reference is 15px, the comment says
  so. Local scan confirms no `brandSp(13|15|18)` remains in `ui/`.
- Round 4 — Android CI run 48216267381 (tip cd9c0a31): lint SUCCESS, all 3,938
  unit tests PASS. The explicit Paparazzi verify gate fails on exactly 3
  goldens, all legitimate image diffs from this lane's UI changes:
  `PaparazziPreviewTest.detailMovieHeroActionsResolving` (diff 3.71%),
  `PaparazziPreviewTest.detailMovieHeroActions` (diff 1.44%),
  `PaparazziPreviewTest.searchLoading` (diff 1.31%). No golden was refreshed —
  a record run (`paparazzi.yml`, `paparazzi-*` branches only) is a separate
  parent decision. Notably the home-rail goldens PASSED (poster-only rails did
  not trip a golden — the home golden does not render the rail rows), and no
  quality-sheet or discovery goldens failed.
- Rebase: main advanced dbc8a899 -> 78f2dd1d while CI ran; branch rebased onto
  the new main before the next push (parent instruction), count recounted,
  invariants re-verified (see commit message).
