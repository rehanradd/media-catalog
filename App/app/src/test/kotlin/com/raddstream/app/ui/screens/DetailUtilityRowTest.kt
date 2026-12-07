package com.raddstream.app.ui.screens

import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertContentDescriptionEquals
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.PostDetail
import com.raddstream.app.ui.theme.RaddStreamTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * DT-5 + removals (Dec 2026): the utility row is two visible actions
 * with captions — Save · Share — plus a More overflow [Report,
 * Similar]. The captions are visible (Audit Q6 put them back), so
 * these tests pin what the page itself can pin: only the two are
 * visible with the menu closed, the overflow carries the rest and
 * fires each one, every target is 48dp, and the row holds at 200%
 * font scale — two actions + More cannot drop out the way the old
 * four-to-five did at 1.3x. The actions are found by their spoken
 * names (contentDescription). The utility Download is gone — it
 * mirrored the primary Download pill directly above it — the Rate
 * thumbs are gone (votes fed an invisible on-device ranker), and
 * the "Notify me" bell is gone (a daily check the viewer never
 * sees), so "Download" appears once on the page now: the hero pill.
 * The scroll to the "More Like This" rail behind Similar is the dead
 * end's bringIntoView, owned by DetailContent — this file pins the
 * tap reaches it (the menu closes), not the scroll itself.
 */
@RunWith(RobolectricTestRunner::class)
class DetailUtilityRowTest {

    @get:Rule
    val compose = createComposeRule()

    private val post = PostDetail(
        id = 1,
        title = "Jawan",
        cleanTitle = "Jawan",
        year = 2023,
        runtimeMinutes = 169,
        contentType = "series",
        posterUrl = null,
        backdropUrls = null,
        imdbRating = "7.0",
        genres = "Action, Thriller",
        synopsis = "A man is driven by a personal vendetta.",
        castNames = "Shah Rukh Khan, Nayanthara",
        industry = "Bollywood",
        language = "Hindi",
        workRef = "jawan-2023",
    )

    private val moviePost = post.copy(contentType = "movie", workRef = null)

    private fun content(
        postDetail: PostDetail = post,
        isSeries: Boolean = true,
        similarTitles: List<Post> = listOf(Post(id = 2, title = "Jawan 2")),
        onReport: () -> Unit = {},
        downloadLabel: String = "Download · 720p · 1.3 GB",
        downloadEnabled: Boolean = true,
        onDownloadPrimary: () -> Unit = {},
        fontScale: Float = 1f,
    ) {
        compose.setContent {
            val density = LocalDensity.current
            CompositionLocalProvider(
                LocalDensity provides Density(density.density, fontScale = fontScale),
            ) {
                RaddStreamTheme {
                    DetailContent(
                        post = postDetail,
                        seasons = emptyList(),
                        workPrints = emptyList(),
                        isSeries = isSeries,
                        resume = null,
                        includedPill = null,
                        playLabel = "Play",
                        playEnabled = true,
                        onPlayPrimary = {},
                        downloadLabel = downloadLabel,
                        downloadEnabled = downloadEnabled,
                        onDownloadPrimary = onDownloadPrimary,
                        onOpenSeason = {},
                        similarTitles = similarTitles,
                        reloadError = null,
                        onRetryReload = {},
                        isFavorite = false,
                        onToggleFavorite = {},
                        onShare = {},
                        onReport = onReport,
                        contentPadding = PaddingValues(0.dp),
                    )
                }
            }
        }
    }

    private fun openOverflow() {
        compose.onNodeWithContentDescription("More actions")
            .performScrollTo()
            .performClick()
    }

    @Test
    fun twoVisibleActionsOnly() {
        content()
        // Audit Q6 (Dec 2026): the captions are back — each action shows
        // its short verb under the icon, and the spoken names still find
        // them. "Download" appears once on the page now: the hero pill's
        // short verb. The removed actions are gone, not hidden: no Rate
        // group, no utility Download mirror, no Follow bell anywhere.
        compose.onNodeWithContentDescription("Save to My List").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Share").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("More actions").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Save").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Share").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("More").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText("Download").assertCountEquals(1)
        compose.onNodeWithText("Rate").assertDoesNotExist()
        compose.onNodeWithContentDescription("Like this title").assertDoesNotExist()
        compose.onNodeWithContentDescription("Dislike this title").assertDoesNotExist()
        // The overflow's actions are not on the page while the menu is
        // closed — Report never at icon parity with Save, Similar never
        // a visible icon at all, Follow never a sixth identical icon.
        compose.onNodeWithText("Report").assertDoesNotExist()
        compose.onNodeWithText("Similar").assertDoesNotExist()
        compose.onNodeWithText("Notify me").assertDoesNotExist()
    }

    @Test
    fun overflowCarriesReportSimilar() {
        content()
        openOverflow()
        compose.onNodeWithText("Report").assertIsDisplayed()
        compose.onNodeWithText("Similar").assertIsDisplayed()
        compose.onNodeWithText("Notify me").assertDoesNotExist()
    }

    @Test
    fun overflowReportFires() {
        var reported = false
        content(onReport = { reported = true })
        openOverflow()
        compose.onNodeWithContentDescription("Report a broken stream").performClick()
        assertEquals(true, reported)
    }

    @Test
    fun overflowSimilarFiresAndClosesTheMenu() {
        content()
        openOverflow()
        compose.onNodeWithContentDescription("Show similar titles").performClick()
        // The tap reaches the scroll-to-rail action and the menu closes
        // behind it — the rail scroll itself is DetailContent's
        // bringIntoView, not this row's to prove.
        compose.onNodeWithText("Report").assertDoesNotExist()
    }

    @Test
    fun primaryPillShowsShortVerbWithFullSpokenName() {
        // P2 (Nov 2026): the hero pill shows the short verb only — the
        // full cost label never fit the narrow pill and wrapped
        // mid-word — while TalkBack still hears the full label. The
        // pill is the only Download on the page now, so this pins it
        // by tag.
        content()
        compose.onNodeWithTag(PrimaryDownloadPillTag)
            .performScrollTo()
            .assertIsDisplayed()
            .assertTextEquals("Download")
            .assertContentDescriptionEquals("Download · 720p · 1.3 GB")
    }

    @Test
    fun targetsAre48dp() {
        content()
        compose.onNodeWithContentDescription("Save to My List")
            .performScrollTo()
            .assertHeightIsAtLeast(48.dp)
        compose.onNodeWithContentDescription("Share")
            .performScrollTo()
            .assertHeightIsAtLeast(48.dp)
        compose.onNodeWithContentDescription("More actions")
            .performScrollTo()
            .assertHeightIsAtLeast(48.dp)
    }

    @Test
    fun iconsHoldAt200PercentFontScale() {
        // The round-6 clip: at 1.3x "Similar" silently dropped out of
        // the old row. At 2.0x every visible action is still on the
        // page, still 48dp — and the captions are still there too
        // (Audit Q6: the short verbs under the icons). TalkBack still
        // hears the full names. Two actions + More cannot drop out
        // the way the old four-to-five did.
        content(fontScale = 2f)
        compose.onNodeWithContentDescription("Save to My List").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Share").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("More actions").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Save").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Share").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("More").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Save to My List")
            .performScrollTo()
            .assertHeightIsAtLeast(48.dp)
        compose.onNodeWithContentDescription("More actions")
            .performScrollTo()
            .assertHeightIsAtLeast(48.dp)
    }

    @Test
    fun movieRowIsTheSameAsSeriesRow() {
        // A film has no next episode and no handle-dependent actions
        // any more — the row is Save · Share + More on a movie exactly
        // as on a series, with no Rate group anywhere.
        content(postDetail = moviePost, isSeries = false, similarTitles = emptyList())
        compose.onNodeWithContentDescription("Save to My List").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Rate").assertDoesNotExist()
        compose.onNodeWithContentDescription("Share").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("More actions").performScrollTo().assertIsDisplayed()
    }
}
