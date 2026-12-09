# D4 — preferred subtitle language reaches Media3 (9 Dec 2026)

App lane, branch `fix/preferred-subtitle-language-media3`, base main `dbc8a899`.
Player-universality gap D4 (lane-C §D4, report §4C): no `setPreferredTextLanguage`
anywhere (grep: zero hits), so native subtitle tracks started on Media3's
locale default until `applyPreferredSubtitleTrack` corrected them after the
tracks reported.

## What changed

- `App/app/src/main/kotlin/com/raddstream/app/player/AudioTrackMatcher.kt` —
  new `preferredTextLanguageTag(preferred: String?): String?`. It converts the
  same stored spelling the subtitle policy reads — a display name ("English"),
  a 2- or 3-letter tag ("en", "hin"), a tagged form ("hi-IN") — into the
  BCP-47 tag Media3 wants, reusing `canonicalLanguageCode` so no second
  language table can disagree with the matcher. A known catalog language comes
  back in its 2-letter form ("English" → "en", "Hindi" → "hi", "Urdu" → "ur");
  a well-formed 2/3-letter code for a language outside the catalog table
  ("de", "por") passes through untouched. Null covers the three non-language
  spellings the store can hold — never-set (null/blank), the literal "Off",
  the literal "Player default" — plus "und" and unknown names ("Klingon"),
  so none of them can leak into the controller as a tag ("Off" would
  canonicalise to "off", a 3-letter string that matches nothing).
- `App/app/src/main/kotlin/com/raddstream/app/viewmodel/PlayerViewModel.kt` —
  `applyPreferredSubtitleTrack()` now writes the tag into the controller
  (`c.trackSelectionParameters.buildUpon().setPreferredTextLanguage(tag).build()`)
  at the top of the function, before the empty-tracks return, so the
  preference is in force for the next item too, not only for a file that
  happens to carry text tracks. The write is change-gated against the current
  `preferredTextLanguages` list — rebuilding the parameters re-runs selection, so
  an unchanged tag is not rewritten on every tracks report. A null tag clears
  a tag an earlier preference wrote. The explicit track override the policy
  sets afterwards still wins over the parameter, and `selectTrack` /
  `toggleStereoOnly` rebuild via `buildUpon()`, so neither clobbers it.

## Tests

- `AudioTrackMatcherTest` — 3 new tests: every stored spelling folds to two
  letters; every non-language spelling is null; a well-formed unknown code
  passes through while an unknown name is refused.
- `viewmodel/PreferredSubtitleLanguageTest` (new) — source-level wiring test
  in the `PlayerExitTest` precedent (the ViewModel's twelve injected deps
  have no fakes and its controller binds a real service, so no JVM test can
  load a title for real): the write exists in `applyPreferredSubtitleTrack`,
  it reads `state.preferredSubtitleLanguage`, it precedes the empty-tracks
  return, it is change-gated, and exactly one `setPreferredTextLanguage` call
  site exists in the file. Device proof of the end-to-end behaviour is still
  owed (a title with two native subtitle languages, preferred language
  non-locale).

## What this does NOT do

- No D2 (native `SubtitleConfiguration` language tags) — separate lane item.
- No D1 multi-subtitle picker, no C1 bare audio/video pairs, no A-21/A-22
  device proof, no recipe engine, no on-device resolver.
- No second preference store: the tag comes from
  `settingsRepository.preferredSubtitleLanguage` via
  `LanguageDefaults.effectiveSubtitleLanguage`, exactly as the policy does.
- No hardcoded languages in the app beyond the matcher's existing catalog
  table; no hosts, URLs, bare IPs, keys or secrets.

## Gate

Android CI (workflow 398476977, `🔨 CI — Android Build & Test`) on the exact
tip; run id + conclusion recorded in `App/docs/SESSION_HISTORY.md`.
No local Gradle on this VM (owner order); CI is the gate. No merge or publish
by this lane — the parent merges.
