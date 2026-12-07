package com.raddstream.app.ui.screens

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.unit.dp
import com.raddstream.app.network.models.LiveTvChannel
import com.raddstream.app.ui.theme.RaddStreamTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class LiveTvChannelCardTest {

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun channelMetaLineIncludesLanguageAndHidesUnknown() {
        val channel = LiveTvChannel(
            id = 1,
            name = "Geo News",
            category = "news",
            country = "PK",
            language = "urdu",
            logoUrl = "",
            streamId = "stream-1",
        )
        assertEquals("News · Pakistan · Urdu", channelMetaLine(channel))

        val unknownLang = channel.copy(language = "Unknown")
        assertEquals("News · Pakistan", channelMetaLine(unknownLang))

        val duplicateValue = channel.copy(country = "Pakistan", language = "pakistan")
        assertEquals("News · Pakistan", channelMetaLine(duplicateValue))

        // Live TV review (Nov 2026): the registry writes two-letter codes
        // ("ur"), not words — the meta line spells the language out.
        val codeLang = channel.copy(language = "ur")
        assertEquals("News · Pakistan · Urdu", channelMetaLine(codeLang))
    }

    @Test
    fun channelMetaLineKeepsTheFullTripleForReligiousPakistanUrdu() {
        // A4-F2: the triple that was truncated mid-segment on the card
        // ("Religious · Pakistan · Ur…") — the data half of the fix: the
        // line itself is built whole, and the card below wraps it to two
        // lines instead of cutting it to one.
        val channel = LiveTvChannel(
            id = 1,
            name = "Madani Channel",
            category = "religious",
            country = "PK",
            language = "urdu",
            logoUrl = "",
            streamId = "stream-1",
        )
        assertEquals("Religious · Pakistan · Urdu", channelMetaLine(channel))
    }

    @Test
    fun channelMetaLineHidesAnUnknownCountry() {
        // "Unknown" labels (Nov 2026): the registry can carry the literal
        // word "Unknown" where a channel's country was never recorded — a
        // missing value, not a country — so the meta line drops the segment
        // instead of reading "News · Unknown · Urdu".
        val channel = LiveTvChannel(
            id = 1,
            name = "Geo News",
            category = "news",
            country = "Unknown",
            language = "urdu",
            logoUrl = "",
            streamId = "stream-1",
        )
        assertEquals("News · Urdu", channelMetaLine(channel))
        assertEquals("News · Urdu", channelMetaLine(channel.copy(country = "N/A")))
        assertEquals("News · Pakistan · Urdu", channelMetaLine(channel.copy(country = "PK")))
    }

    @Test
    fun countryLabelDropsPlaceholdersButPassesUnknownCodesThrough() {
        assertNull(countryLabel("Unknown"))
        assertNull(countryLabel("unknown"))
        assertNull(countryLabel("N/A"))
        assertNull(countryLabel(null))
        assertNull(countryLabel("  "))
        assertEquals("Pakistan", countryLabel("PK"))
        assertEquals("xx", countryLabel("xx"))
    }

    @Test
    fun languageLabelMapsCodesAndPassesUnknownThrough() {
        // Live TV review (Nov 2026): mirrors countryLabel — known codes
        // map to names, unknown codes pass through untouched, never guessed.
        assertEquals("Urdu", languageLabel("ur"))
        assertEquals("Urdu", languageLabel("urdu"))
        assertEquals("Urdu", languageLabel("Urdu"))
        assertEquals("Hindi", languageLabel("hi"))
        assertEquals("English", languageLabel("en"))
        assertEquals("Punjabi", languageLabel("pa"))
        assertEquals("Tamil", languageLabel("ta"))
        assertEquals("Telugu", languageLabel("te"))
        assertEquals("Bengali", languageLabel("bn"))
        assertEquals("Malayalam", languageLabel("ml"))
        assertEquals("xx", languageLabel("xx"))
        assertEquals(null, languageLabel(null))
        assertEquals(null, languageLabel("  "))
    }

    @Test
    fun liveTvChannelCardAnnouncesLanguageInSemantics() {
        val channel = LiveTvChannel(
            id = 2,
            name = "ARY Digital",
            category = "entertainment",
            country = "PK",
            language = "Urdu",
            logoUrl = "",
            streamId = "stream-2",
        )
        compose.setContent {
            RaddStreamTheme {
                LiveTvChannelCard(
                    channel = channel,
                    onClick = {},
                    modifier = Modifier.width(180.dp),
                )
            }
        }
        compose.onNode(
            hasContentDescription("ARY Digital, live · Entertainment · Pakistan · Urdu"),
        ).assertExists()
    }

    @Test
    fun channelShortMetaLineIsCategoryPlusLanguage() {
        // Video-audit #36 (Nov 2026): the tile's ONE displayed meta line
        // is category + language ("News · Urdu") — the full triple wrapped
        // to 2–3 lines and the language, the segment that tells two
        // same-name channels apart, was the part that vanished. The full
        // triple survives in the card's spoken sentence ([channelMetaLine]).
        val channel = LiveTvChannel(
            id = 1,
            name = "Geo News",
            category = "news",
            country = "PK",
            language = "urdu",
            logoUrl = "",
            streamId = "stream-1",
        )
        assertEquals("News · Urdu", channelShortMetaLine(channel))

        val madani = channel.copy(name = "Madani Channel", category = "religious")
        assertEquals("Religious · Urdu", channelShortMetaLine(madani))

        // An unknown language drops out instead of reading "Unknown".
        assertEquals("News", channelShortMetaLine(channel.copy(language = "Unknown")))
        // A language that duplicates the category is not repeated.
        assertEquals("News", channelShortMetaLine(channel.copy(country = "Pakistan", language = "pakistan")))
    }

    @Test
    fun channelMetaFitsGridWidthWithoutTruncating() {
        // Screenshot pass 2 (30 Nov 2026): the 48dp star shared the meta
        // row, so in the three-column grid (~101dp cards) the category
        // line had ~41dp and truncated on every card ("News · Ur…"). The
        // meta owns the full width now. The pin is metric-independent
        // (same run, same font): the meta node's allocated width must
        // cover the same text's intrinsic width in the same style.
        val channel = LiveTvChannel(
            id = 1,
            name = "Geo News",
            category = "news",
            country = "PK",
            language = "urdu",
            logoUrl = "",
            streamId = "stream-1",
        )
        compose.setContent {
            RaddStreamTheme {
                Column {
                    LiveTvChannelCard(
                        channel = channel,
                        onClick = {},
                        modifier = Modifier.width(104.dp),
                    )
                    Text(
                        text = "News · Urdu",
                        style = MaterialTheme.typography.labelSmall,
                        maxLines = 1,
                        modifier = Modifier.testTag("liveTv_metaReference"),
                    )
                }
            }
        }
        val metas = compose.onAllNodesWithTag("liveTv_channelMeta", useUnmergedTree = true)
            .fetchSemanticsNodes()
        assertEquals(1, metas.size)
        val references = compose.onAllNodesWithTag("liveTv_metaReference", useUnmergedTree = true)
            .fetchSemanticsNodes()
        assertEquals(1, references.size)
        assertTrue(
            "meta gets ${metas[0].boundsInRoot.width}px but \"News · Urdu\" needs " +
                "${references[0].boundsInRoot.width}px — it truncates",
            metas[0].boundsInRoot.width >= references[0].boundsInRoot.width - 1f,
        )
    }

    @Test
    fun channelMetaTakesNaturalHeightWithNoBlankSecondLine() {
        // P2-9 (B-40): reverses the old minLines = 2 pin. The reserve
        // bought equal heights with a blank second line under every short
        // meta ("News") — visible gaps, top-heavy cards. Cards now take
        // their natural height and the grid aligns by the fixed 16:9 logo
        // plate, so a one-line meta is one line tall.
        //
        // The pin is metric-independent: the card meta must measure
        // exactly as tall as the same text in the same style with the
        // same bottom padding and maxLines = 1. With the old minLines = 2
        // the card meta would be a full line (~16dp) taller than the
        // reference, far outside the 1px tolerance. Video-audit #36 made
        // the displayed meta the short line ("News" here — the language
        // is Unknown, so it drops out); the reference is that same short
        // text in the same labelSmall style. Whether a long name wraps to
        // two lines is pinned by the Paparazzi populated golden, and
        // Robolectric wrap behaviour is font-metric dependent — the first
        // version of this test asserted a wrap and failed on CI with both
        // metas at 35px, one line (run 45799626946), and the wrap pin that
        // fixup 69356fcc removed died the same way.
        //
        // The tag lives inside Card(onClick = …), a clickable that merges
        // its descendants' semantics into the card node — so the merged
        // tree has no meta node at all (CI 44646400985 found 0 nodes) and
        // the lookup searches the unmerged tree (A4-F2 fixup 3, same tag).
        val short = LiveTvChannel(
            id = 1,
            name = "Geo News",
            category = "news",
            country = "PK",
            language = "Unknown",
            logoUrl = "",
            streamId = "stream-1",
        )
        compose.setContent {
            RaddStreamTheme {
                Column {
                    LiveTvChannelCard(
                        channel = short,
                        onClick = {},
                        modifier = Modifier.width(180.dp),
                    )
                    Text(
                        text = "News",
                        style = MaterialTheme.typography.labelSmall,
                        maxLines = 1,
                        modifier = Modifier.width(160.dp).padding(bottom = 10.dp)
                            .testTag("liveTv_metaReference"),
                    )
                }
            }
        }
        val metas = compose.onAllNodesWithTag("liveTv_channelMeta", useUnmergedTree = true)
            .fetchSemanticsNodes()
        assertEquals(1, metas.size)
        val references = compose.onAllNodesWithTag("liveTv_metaReference", useUnmergedTree = true)
            .fetchSemanticsNodes()
        assertEquals(1, references.size)
        assertEquals(
            references[0].boundsInRoot.height,
            metas[0].boundsInRoot.height,
            1.0f,
        )
    }

    @Test
    fun deadChannelCardWearsUnavailableInsteadOfLive() {
        // NV-3 (Dec 2026): a channel this device learned is dead marks
        // itself in the grid — "Unavailable" where a live channel wears
        // "LIVE". PROOF OF WHICH SIDE WAS WRONG (run 47713801279 failed
        // this test on `onNodeWithText("Unavailable").assertIsDisplayed()`,
        // merged tree): the badge text is paint-only BY DESIGN — its Row
        // carries `.clearAndSetSemantics { }` (Robo run 2: one sentence
        // per card; the logo, badge and texts are paint, exactly like the
        // name and meta texts, which are cleared the same way). A
        // semantics-cleared subtree is not in the merged tree, so a
        // merged-tree lookup can never find the badge — and Compose's own
        // `SemanticsNodeInteraction.isDisplayed()` returns false "if no
        // matching node is found", which is why the failure read "is not
        // displayed" instead of "not found". Production was right: the
        // Text is composed with `stringResource(live_tv_channel_unavailable)`
        // whenever `isDead` is true. So the badge is pinned where paint
        // lives — the UNMERGED tree, which the framework docs say is "for
        // tests with a special need to inspect implementation detail within
        // children" — and the spoken sentence is pinned where a
        // screen-reader viewer hears it, in the merged tree. Both read
        // the same `isDead` flag, so a live badge cannot survive either.
        val channel = LiveTvChannel(
            id = 2,
            name = "ARY Digital",
            category = "entertainment",
            country = "PK",
            language = "Urdu",
            logoUrl = "",
            streamId = "stream-2",
        )
        compose.setContent {
            RaddStreamTheme {
                LiveTvChannelCard(
                    channel = channel,
                    onClick = {},
                    modifier = Modifier.width(180.dp),
                    isDead = true,
                )
            }
        }
        // The badge is painted: "Unavailable" is laid out and visible,
        // and no "LIVE" badge survives anywhere on the card.
        compose.onNodeWithText("Unavailable", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithText("LIVE", useUnmergedTree = true).assertDoesNotExist()
        // The card announces the dead state in its one spoken sentence.
        compose.onNode(
            hasContentDescription("ARY Digital, unavailable · Entertainment · Pakistan · Urdu"),
        ).assertExists()
    }
}
