# G5: auto-start authoritative — resolveStartBand / autoStartBundle (9 Dec 2026)

Branch `fix/auto-start-authoritative`, base main `dbc8a899`. App only — no
server, panel, DB or live changes. Parent merges; this lane does not merge
or publish.

## What it fixes

Auto-start had three paths that could land on 1080p despite the 720p phone
policy (player-universality §4C row A-16 / capability report §6):

- (a) `resolveStartBand` returned the server's staged best rung when
  `stagedAuto` was false — which is also what a Play-button staging
  carries (the winner's print band, not a viewer tap).
- (b) Last resort was `rungBands.first()` — server order, best first.
- (c) Auto disabled itself on a single-rung ladder or when
  `armQualityChoices` never ran (deep link / local file), and then the
  bundle's first rendition (server-best, often 1080p) played unmodified.

## What changed (9 files, +455/−50)

- `PlayerDefaults.kt`: new `resolveStartBandDetailed` + `StartBandSource`
  (tapped rung / Settings default / auto default / staged band / 480p
  fallback / cheapest rung). Precedence now: explicit tap → Settings
  default → auto default → staged band → 480p fallback → cheapest rung.
  The staged band wins only when the staging says it was an explicit tap;
  the last resort is the cheapest rung, never server order.
  `resolveStartBand` is a thin wrapper, same signature.
- `DetailViewModel.stageAutoLadder`: new `explicitStart` parameter; the
  Play-button winner path passes `false` (the winner's band is not a tap).
  The rung-tap path keeps the old rule (explicit exactly when not Auto).
- `PlayerViewModel.armQualityChoices`: uses the detailed resolver, passes
  `staged.explicitStart`, logs one line per arm naming the path that chose
  the start rung. `armLocalQualityChoices` logs the same shape.
- `PlaybackService.armAutoQuality`: no staged plan → arms the director on
  the ladder the bundle itself carries (`bundleLadderRungs`) plus the
  device/network-aware auto default (phone 720p / tablet 1080p / slow
  480p), and logs it. Staged plans win exactly as before.
- `PlaybackService.autoStartBundle`: swaps whenever Auto owns the start
  (`isAuto`), not only when the ladder can move — a single-rung Auto
  ladder still swaps off the server-best rendition. A manual choice still
  never swaps. Logs the swap (one line per play start).
- `AutoQualityDirector.isAuto()`: Auto ownership independent of rung count.
- `PlayBundle.kt`: `bundleLadderRungs` — pure bundle-to-ladder mapping.
- Known limit, documented in code: the service-side fallback does NOT
  apply the Data Saver cap (the service cannot read that setting — no DI);
  a deep-linked play on mobile data starts at the auto default, not the
  capped 480p. The staged path still caps.

## Tests

- `PlayerDefaultsTest`: Auto on + phone + staged 1080p → 720p
  (AUTO_DEFAULT); single-rung ladder → auto default, Auto on; viewer tap
  still wins over the auto default; Settings default wins over a
  non-explicit staged band; source naming. Two old tests updated
  deliberately: the last resort is now the cheapest rung, not
  `rungBands.first()` ("1080p" → "480p" / "720p").
- `PlayerPolicyBridgeTest`: single-rung Auto ladder is `isAuto` true
  (though `isEnabled` false); manual choice is `isAuto` false.
- `AutoLadderBundleTest`: `bundleLadderRungs` round-trip, duplicate-band
  collapse to the best-ranked handle, skips band-less/handle-less
  renditions.

## Verification

- Android CI (workflow 398476977, 🔨 CI — Android Build & Test) run
  **48212945384** on tip `d049f8ba` (workflow_dispatch): **SUCCESS**.
  The push-triggered run 48212864843 on the same tip was cancelled by the
  dispatch (concurrency cancel-in-progress) — not a failure.
- No local Gradle on this VM (owner order) — CI is the gate.
- Main verified firsthand with `git ls-remote` before push and before the
  docs commit: still `dbc8a899`, no rebase needed.

## Not fixed / not built

- A1/A2 (manual pick pinning, in-manifest switch), B1/B2, A-17, A-19,
  A-20, A-23, G9 — other lanes' items, untouched.
- C1 bare video+audio pairs (parked latent), A-21/A-22 device proof —
  explicitly not built.
- Device proof of the 720p start is still owed (Revyl live-test gate):
  the log lines (`auto-start: … source=…`) are what the next Revyl-style
  report reads to name the path that fired.
