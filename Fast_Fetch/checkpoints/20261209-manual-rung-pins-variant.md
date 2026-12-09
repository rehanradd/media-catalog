# Manual rung pick pins the in-manifest variant (A1, player-universality)

**Date:** 9 Dec 2026, ~07:15–08:00 PKT. **Branch:** `fix/manual-rung-pins-variant` (app lane A1, item 4 of 8; base main `dbc8a899`, verified firsthand via `git ls-remote` — main had not moved, no rebase needed).

**Problem (lane C row A1):** picking "1080p" in the Quality sheet chose the 1080p *source*; Media3 could still drop to 480p inside that master's variants on a slow link, and the sheet's "Playing" marker named the rung, not the variant actually playing.

**Fix (app only, no server code touched):**
- `player/PlayerDefaults.kt`: pure `maxVideoHeightForBand` (ladder vocabulary 2160p/1080p/720p/480p/sd, plus generic `<n>p`; unknown band pins nothing), `maxVideoSizeForBand` (width unconstrained — the "p" names the height), `manualVideoConstraint(auto, band)` (manual writes the cap, Auto clears it), `playingVideoVariantLabel` ("1080p · 5.8 Mbps").
- `viewmodel/PlayerViewModel.kt`: `selectQualityBand` applies the cap on a manual pick and clears it on Auto, before the same-rung early return (picking the rung already playing still pins it); `manualVideoBand` is re-asserted on every `onTracksChanged` — the same re-application path as the audio preference, so a failover hop (item rebuild) or a player rebuild (decoder-mode change) keeps the pin; `armQualityChoices` derives the pin from the plan (a non-Auto start band is a decision and pins too); cleared on a new bundle and for local files, so a pin never leaks across titles. The pin cannot fight Auto: a manual pick configures Auto off, and Auto re-arms only when the pin is cleared. `TrackMapper.selectedVideoFormat` reads the selected video Format; `onTracksChanged` writes its height/bitrate into `PlayerUiState.playingVideoHeight/playingVideoBitrate` (keeps the last known value when a report names none, like frameRate).
- `ui/screens/PlayerSheets.kt`: `QualitySheet` shows the live variant next to the "Playing" marker on the picked rung's row, and on the Auto row while Auto is on.
- Tests: 4 new cases in `PlayerDefaultsTest` (manual pick writes the cap; Auto clears it even with a band still named; unknown band pins nothing; variant label formatting). The ViewModel itself has no fakes anywhere in the repo (its 8 injected deps), so the decision lives in the tested pure functions; device proof of the pin on a real HLS master is still owed, like every player behaviour.

**Not built:** no C1 bare pairs, no A-21/A-22 device proof, no auto rung-switch override (lane A2's job), no recipe engine, no resolver.

**Verification:** Android CI (workflow 398476977) on the exact tip — run id + conclusion recorded in `App/docs/SESSION_HISTORY.md`. No Paparazzi golden churn: no snapshot test renders the Quality sheet, and the new state fields default to null (variant label absent) until the first tracks report.

(Count claim updated 349→350 / 346→347 dated: +1 new session note.)
