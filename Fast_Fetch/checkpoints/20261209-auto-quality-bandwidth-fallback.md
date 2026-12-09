# Auto-quality bandwidth fallback sample (A4) — 2026-12-09

Player-universality A4 (lane-C row A4, §4C): Auto samples stop when nothing
loads. Samples come only from finished/cancelled loads, so a fully-buffered
progressive file yields no new samples and Auto cannot react to a network
that dies after buffering ends — only the stall step-down can, and only on
Auto. No code change was needed for the common case (HLS/DASH segment loads
keep samples flowing); this lane covers progressive.

## What changed (App only, 3 edited + 2 test files)

- `AdaptiveQualitySwitcher` (`player/AdaptiveQuality.kt`): the load-sample
  accept path is now shared (`acceptRawSample`), and `pushEstimate(bps)`
  feeds a throughput estimate that is already in bits per second into the
  same ring under the same outlier guard, smoothing and step-down strikes.
  A fallback estimate can neither collapse the estimate nor downgrade
  quality on its own say-so — the switcher's thresholds still govern.
- `AutoQualityDirector` (`player/PlayerPolicyBridge.kt`): `push()` now
  takes the caller's clock (`nowMs`, like the stall tracker's) and records
  the last ACCEPTED real sample; `pushFallbackEstimate(bps, nowMs,
  quietForMs)` feeds the meter estimate only when no real load sample
  arrived within the quiet window, so a real sample always takes
  precedence. Refused (zero-byte) real samples do not refresh the clock.
  `configure()` resets the clock per title.
- `PlaybackService` (`player/PlaybackService.kt`): the analytics listener
  now overrides `onBandwidthEstimate` — the listener path Media3 already
  drives, no new measurement path invented — and records the meter's latest
  estimate (`lastMeterEstimateBps`, volatile). `evaluateAutoQuality` feeds
  it as a FALLBACK sample once per tick (quiet window =
  `AUTO_QUALITY_TICK_MS`, 2 s), before `targetBand()`, only while READY and
  playing. `armAutoQuality` clears the recorded estimate on every load so a
  previous title's number never feeds the new title's director. The stall
  watchdog still owns no-progress failover; the fallback feeds the Auto
  director only — the two are not merged.

## Tests (7 new, pure JUnit, no device)

- `AdaptiveQualityTest`: a meter estimate feeds the same ring as a load
  sample (same 7-sample slow chain steps 1080p → 480p); zero/negative
  estimates refused without disturbing the estimate.
- `PlayerPolicyBridgeTest`: a fallback feeds only after a quiet tick; a
  real load sample always takes precedence (measured from the LATEST real
  sample; a refused real sample does not refresh the clock); eight quiet
  ticks of a 4 Mbps meter estimate step 1080p → 720p through the switcher's
  own confirmation window; a fallback never feeds while Auto is unarmed
  (manual band, single-rung ladder); a re-arm clears the real-sample clock
  for the new title.
- Existing director `push` call sites updated to the new 3-arg signature
  (all pass `0L` — the fallback clock is irrelevant to those tests).

## What it does NOT fix

- A network that dies after buffering ends is still only *detected* by the
  stall step-down (A3, already green) once playback actually stalls — the
  fallback keeps the director's picture current from the meter's last
  estimate, it does not invent a live measurement while nothing loads.
- No device proof: no live progressive title was played to watch a fallback
  step-down happen on a phone; the proof is unit-level (thresholds and
  precedence), not a Revyl run.

**Local runs:** none — CI is the gate (no local Gradle on this VM, owner
order). Verification is Android CI on the new tip. Not merged by this lane
— awaiting the parent's gate (merge, fresh APK from the merge-tip CI run on
main).
