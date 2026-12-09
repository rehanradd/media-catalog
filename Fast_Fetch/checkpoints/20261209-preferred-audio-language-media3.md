# Preferred audio language handed to Media3 (player-universality B2) — 2026-12-09

Branch `fix/preferred-audio-language-media3`, rebased onto main `051f9dae` (was `dbc8a899`).
Player-universality lane C gap B2: no `setPreferredAudioLanguage`
anywhere (grep: zero hits), so before the first `onTracksChanged`
fired Media3 played its locale default and our policy corrected it
only after the tracks report; a manual pick was an override, not a
standing selector preference, so a failover hop rebuilt the item and
relied on the re-application path.

## Code

- `player/AudioTrackMatcher.kt`: new `preferredAudioLanguageTag`
  — the same `canonicalLanguageCode` mapping the matcher uses,
  resolved to the BCP-47 (2-letter) form via the reverse table, so
  "Hindi" / "hi" / "hin" all become "hi" and "en" / "eng" become
  "en". A code the table does not know ("ru", "rus") passes through
  untouched — Media3 normalises 639-2 to 639-1 itself (B1 owns the
  table, not this lane). Stored words that are not a language return
  null, so the selector preference is cleared instead of set to a
  word no track could match: "Player default", "Off", "und".
- `player/PlayerPolicyBridge.kt`: `AudioTrackPolicy`
  gains the one-line `preferredAudioLanguageTag` passthrough, so
  the ViewModel goes through the seam exactly as `pickPreferred` does.
- `viewmodel/PlayerViewModel.kt`: `applyPreferredAudioTrack` now
  writes the standing preference into the controller once —
  `c.trackSelectionParameters.buildUpon().setPreferredAudioLanguage(tag)`
  — before its early returns, so "Player default" (or no preference)
  clears a stale value. Only the stored / region value is written;
  the manual pick stays an override. The write is skipped when the
  selector already holds the tag, and the live parameters are read
  (not a cached value), so the write re-arms itself when the service
  rebuilds its player underneath. The manual override is untouched:
  the builder copies it, and an override outranks a preference.

## CI fix (same branch, 07:52 PKT)

Android CI run 48213199355 on the first tip FAILED at
`:app:compileDebugKotlin` — one error, mine: `Unresolved reference
'preferredAudioLanguage'` at `PlayerViewModel.kt:3319`. Media3
1.11 holds the preference as a language LIST
(`TrackSelectionParameters.preferredAudioLanguages`, verified
against the API reference) — no singular getter exists, while the
singular `setPreferredAudioLanguage` setter does. Fixed: the
skip-guard now compares `preferredAudioLanguages` against
`listOfNotNull(tag)` (null tag = empty list). Backend CI on the
same tip was SUCCESS (run 48212555618).

## Tests

3 new tests in `AudioTrackMatcherTest`
(`preferredAudioLanguageTag`: names/codes/region tags resolve to
one BCP-47 tag; unknown codes pass through; null/blank/"Player
default"/"Off"/"und"/"Unknown" are null) + 1 in
`PlayerPolicyBridgeTest` (the seam hands the tag through). No
ViewModel-level test: no mocking harness exists for
`MediaController` in this suite (the existing VM tests assert
constants only), so the one-line write is covered by Android CI
compile + the tag tests. No device proof needed: this is a
selector parameter, not a new playback path.

## Docs

- Session log: `App/docs/SESSION_HISTORY.md`.
- CONTINUITY rotation: none needed — `CONTINUITY.md` stays under
  its ceilings after this entry and the rebase onto `051f9dae`
  (95 lines, 11,955 bytes; limits 120 lines / 12,000 bytes,
  verified firsthand). The rebase conflict was docs-only
  (`CONTINUITY.md` count line + rotated-history bullets), resolved
  by recounting firsthand; `checkpoints/README.md` keeps main's
  block verbatim below this lane's bullet.
  `test_docs_invariants.py`: 22 tests OK.
- Count claim updated 352 → 353 / 349 → 350 dated: +1 new session note.
