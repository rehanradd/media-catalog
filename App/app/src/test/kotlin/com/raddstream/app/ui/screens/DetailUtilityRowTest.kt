package com.raddstream.app.ui.screens

import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertContentDescriptionEquals
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.PostDetail
import com.raddstream.app.ui.theme.RaddStreamTheme
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Spacious pass (Dec 2026): the utility row is GONE from Detail —
 * Save + Share live in the top bar's corner cluster, Report +
 * Similar in its More overflow (both owned by the outer Detail
 * screen, not by [DetailContent]). These tests pin what the page
 * itself can pin: no Save/Share/More node survives in the content,
 * the overflow's actions are not on the page while the menu is
 * closed — they were never in the content at all — and the hero
 * pill is still the only Download on the page. The removed actions
 * are gone from the content, not hidden: no Rate group, no utility
 * Download mirror, no Follow bell anywhere.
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
                        onReport = {},
                        contentPadding = PaddingValues(0.dp),
                    )
                }
            }
        }
    }

    @Test
    fun utilityRowIsGoneFromDetailContent() {
        content()
        // The row's actions live in the top bar now, not in the
        // content — no Save/Share/More node, no visible caption.
        compose.onNodeWithContentDescription("Save to My List").assertDoesNotExist()
        compose.onNodeWithContentDescription("Share").assertDoesNotExist()
        compose.onNodeWithContentDescription("More actions").assertDoesNotExist()
        compose.onNodeWithText("Save").assertDoesNotExist()
        compose.onNodeWithText("Share").assertDoesNotExist()
        compose.onNodeWithText("More").assertDoesNotExist()
        compose.onAllNodesWithText("Download").assertCountEquals(1)
        compose.onNodeWithText("Rate").assertDoesNotExist()
        compose.onNodeWithContentDescription("Like this title").assertDoesNotExist()
        compose.onNodeWithContentDescription("Dislike this title").assertDoesNotExist()
        // Report and Similar are top-bar More menu items now — they
        // are not in the content either, menu open or closed.
        compose.onNodeWithText("Report").assertDoesNotExist()
        compose.onNodeWithText("Similar").assertDoesNotExist()
        compose.onNodeWithText("Notify me").assertDoesNotExist()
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
    fun noUtilityRowAt200PercentFontScale() {
        // The round-6 clip: at 1.3x "Similar" silently dropped out of
        // the old row. The row is gone now, so at 2.0x there is
        // nothing to clip — the pill is still on the page, and no
        // utility action reappears at any scale.
        content(fontScale = 2f)
        compose.onNodeWithTag(PrimaryDownloadPillTag)
            .performScrollTo()
            .assertIsDisplayed()
        compose.onNodeWithContentDescription("Save to My List").assertDoesNotExist()
        compose.onNodeWithContentDescription("Share").assertDoesNotExist()
        compose.onNodeWithContentDescription("More actions").assertDoesNotExist()
    }

    @Test
    fun movieContentHasNoUtilityRowEither() {
        // A film has no next episode and no handle-dependent actions
        // any more — the content carries no utility row on a movie
        // exactly as on a series, with no Rate group anywhere.
        content(postDetail = moviePost, isSeries = false, similarTitles = emptyList())
        compose.onNodeWithContentDescription("Save to My List").assertDoesNotExist()
        compose.onNodeWithText("Rate").assertDoesNotExist()
        compose.onNodeWithContentDescription("Share").assertDoesNotExist()
        compose.onNodeWithContentDescription("More actions").assertDoesNotExist()
    }
}
