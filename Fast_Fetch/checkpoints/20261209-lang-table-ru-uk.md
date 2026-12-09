# Language table: Russian/Ukrainian + the catalog's other dubs (B1, 2026-12-09)

Branch `fix/lang-table-ru-uk`, from main `dbc8a899`. Player-universality
lane-C gap B1 (app fix item 1 of 8, user order 07:11 PKT 9 Dec — slot in
after the current 7 app items, smallest first).

What changed (App only, 2 files, +79/−0): `AudioTrackMatcher.kt`
`TWO_TO_THREE` gains `"ru" to "rus"`, `"uk" to "ukr"`, `"pt" to "por"`,
`"de" to "deu"`, `"ar" to "ara"`, `"tr" to "tur"`; `CODE_TO_NAME` gains
`"rus" to "Russian"`, `"ukr" to "Ukrainian"`, `"por" to "Portuguese"`,
`"deu" to "German"`, `"ara" to "Arabic"`, `"tur" to "Turkish"`. Pure
table change — no logic touched. `canonicalLanguageCode`,
`displayName`, `displayAudioName`, `match` and the label fallback all
read these two tables, so the additions flow through everywhere:
a Russian-preferring user can now match by tag (`ru`/`rus`), by name
("Russian"), and by label ("Russian" in a label-only pack), and
`displayName("rus")` returns "Russian" instead of null, so the Tracks
sheet prints the name instead of falling back to the raw tag. The
insertunit 9-track case is exactly this.

Tests: `AudioTrackMatcherTest` gains 4 B1 tests — `displayName`
returns the six new names; `canonicalLanguageCode` folds the six new
two-letter codes (plus case + name forms for Russian); a Russian
preference matches a Russian track by tag (2- and 3-letter), by name,
and by label-only pack, and the sheet prints "Russian" for a
`rus`/`audio_0` track; and the original sixteen languages still
resolve unchanged (all 16 two→three mappings + all 16 display names
asserted, so a future table edit cannot silently drop one).

**Local runs:** none — CI is the gate (no local Gradle on this VM,
owner order). Android CI (workflow 398476977) dispatched on the exact
tip; run id + conclusion in the lane's final report to the parent.
Not merged by this lane — the parent merges (merge by ref update, APK
only from the merge-tip CI run).

**Deliberately not built:** B2 (hand the preference to Media3),
C1 (bare video+audio pairs), A-21/A-22 (device proof), no recipe
engine, no on-device resolver. General fix only — a language table,
not one-title or one-host work.
