package com.raddstream.app.ui.screens

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipe
import androidx.compose.ui.unit.dp
import com.raddstream.app.network.models.Post
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.HomeSection
import com.raddstream.app.viewmodel.HomeUiState
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * The Home header (2026-11-17, coins removal): the header is logo-only —
 * the Check-in pill and the Coin Wallet pill are gone, and with them the
 * check-in sheet, the streak ladder and the coin balance. What this pins
 * is the header itself: the centred logo stays, no pill exists in any
 * state, and the filter chips under it still filter the rails in place,
 * with the hero full-bleed edge-to-edge (P1-5).
 */
@RunWith(RobolectricTestRunner::class)
class HomeHeaderTest {

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun headerIsLogoOnlyWithNoCoinOrCheckInSurface() {
        compose.setContent {
            RaddStreamTheme {
                HomeContent(state = HomeUiState(), heroAutoplay = false)
            }
        }
        compose.onNodeWithTag(HomeLogoTag).assertIsDisplayed()
        // The pills are gone, not hidden: no tag, no text, in any state.
        compose.onNodeWithTag("checkInPill").assertDoesNotExist()
        compose.onNodeWithTag("coinWalletPill").assertDoesNotExist()
        compose.onNodeWithText("Check-in:").assertDoesNotExist()
        compose.onNodeWithText("COIN WALLET").assertDoesNotExist()
        compose.onNodeWithText("coins").assertDoesNotExist()
    }

    // B-9 (audit, Nov 2026): sentence case everywhere. The header wordmark
    // paints the brand name exactly as brand.properties defines it
    // ("RADD Stream") — the old .uppercase() forced "RADD STREAM", the
    // all-caps wordmark the audit names as the fastest "old app" tell.
    // The caps form must not exist anywhere in the header, and the
    // sentence-case form must be the one on screen.
    @Test
    fun headerWordmarkIsSentenceCaseNotAllCaps() {
        compose.setContent {
            RaddStreamTheme {
                HomeContent(state = HomeUiState(), heroAutoplay = false)
            }
        }
        compose.onNodeWithTag(HomeLogoTag).assertIsDisplayed()
        compose.onNodeWithText("RADD Stream").assertIsDisplayed()
        compose.onNodeWithText("RADD STREAM").assertDoesNotExist()
    }

    // ── the filter chips ───────────────────────────────────────────────

    private fun fakePost(id: Int, title: String, contentType: String) = Post(
        id = id,
        title = title,
        cleanTitle = title,
        year = 2026,
        contentType = contentType,
        posterUrl = null,
        imdbRating = "7.0",
        genres = "Drama",
        industry = "Bollywood",
        language = "Hindi",
    )

    private fun filterState() = HomeUiState(
        sections = listOf(
            HomeSection(
                key = "series",
                title = "Series Rail",
                type = "series",
                items = (1..7).map { fakePost(100 + it, "Series Show $it", "series") },
            ),
            HomeSection(
                key = "movie",
                title = "Movies Rail",
                type = "movie",
                items = (1..7).map { fakePost(200 + it, "Movie Title $it", "movie") },
            ),
        ),
    )

    // Lazy feed (home fix, Nov 2026): a rail below the fold is not
    // composed until it scrolls into view, so assertExists on it fails
    // outright. Drag until the text is composed (bounded, so a genuinely
    // missing node still fails loudly at the assert that follows). A
    // controlled drag, not a swipeUp fling: a fast fling can overshoot the
    // target and dispose it before the check runs.
    // First-run (video audit #11): the search runs BOTH ways — down, then
    // back up. A chip tap re-filters the feed in place while the list
    // keeps its scroll offset, so the target rail can end up ABOVE the
    // viewport (the tap hid the rails below it); a down-only search then
    // walks away from it for all 12 drags and the assert fails on a rail
    // that is on screen. The Pick 3 card made this real: it now composes
    // in this test's brand-new-viewer state and shifts where the offset
    // lands after a filter change.
    private fun scrollToText(text: String) {
        repeat(12) {
            if (compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()) return
            compose.onRoot().performTouchInput {
                swipe(
                    start = Offset(center.x, center.y * 1.6f),
                    end = Offset(center.x, center.y * 0.6f),
                    durationMillis = 400,
                )
            }
            compose.waitForIdle()
        }
        repeat(12) {
            if (compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()) return
            compose.onRoot().performTouchInput {
                swipe(
                    start = Offset(center.x, center.y * 0.6f),
                    end = Offset(center.x, center.y * 1.6f),
                    durationMillis = 400,
                )
            }
            compose.waitForIdle()
        }
    }

    // Same, toward the top of the feed — used to bring the filter chips
    // back into view after scrolling down to the rails. The drag starts
    // inside the list (30% down the screen), not at the very top: a
    // swipeDown starts on the pinned header, which does not scroll the
    // feed, so the chips never come back.
    private fun scrollBackToText(text: String) {
        repeat(12) {
            if (compose.onAllNodesWithText(text).fetchSemanticsNodes().isNotEmpty()) return
            compose.onRoot().performTouchInput {
                swipe(
                    start = Offset(center.x, center.y * 0.6f),
                    end = Offset(center.x, center.y * 1.6f),
                    durationMillis = 400,
                )
            }
            compose.waitForIdle()
        }
    }

    @Test
    fun filterChipsShowAllFiveAndAre36dpTall() {
        compose.setContent {
            RaddStreamTheme { HomeContent(state = filterState(), heroAutoplay = false) }
        }
        compose.onNodeWithTag(HomeFilterRowTag).assertIsDisplayed()
        listOf("ALL", "MOVIES", "SERIES", "ANIME", "KPOP").forEach {
            compose.onNodeWithText(it).assertIsDisplayed()
        }
        val bounds = compose.onNodeWithTag("filterChip_All").fetchSemanticsNode().boundsInRoot
        with(compose.density) {
            assertTrue("ALL chip below 36dp chip height", bounds.height.toDp() >= 36.dp)
        }
    }

    @Test
    fun tappingAChipFiltersTheRailsInPlace() {
        compose.setContent {
            RaddStreamTheme { HomeContent(state = filterState(), heroAutoplay = false) }
        }
        // Existence, not display: the rails sit below the hero, so their
        // headers are below the first fold. A lazy feed does not compose
        // them until they scroll into view, so bring each into view to
        // prove it exists — then scroll back to the chips, which must stay
        // tappable for the tap below.
        scrollToText("Series Rail")
        compose.onNodeWithText("Series Rail").assertExists()
        scrollToText("Movies Rail")
        compose.onNodeWithText("Movies Rail").assertExists()
        scrollBackToText("SERIES")
        // The chip is composed now, but a swipe can leave it only partly
        // in view — scroll it fully on screen before the tap lands.
        compose.onNodeWithText("SERIES").performScrollTo().performClick()
        compose.onNodeWithText("Movies Rail").assertDoesNotExist()
        scrollToText("Series Rail")
        compose.onNodeWithText("Series Rail").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun tappingTheActiveChipAgainRestoresAll() {
        compose.setContent {
            RaddStreamTheme { HomeContent(state = filterState(), heroAutoplay = false) }
        }
        // Two taps in a row, nothing scrolled in between: the chip stays in
        // view for both, so the restore is a tap, not a scroll-then-tap.
        compose.onNodeWithText("SERIES").performClick()
        compose.onNodeWithText("Movies Rail").assertDoesNotExist()
        compose.onNodeWithText("SERIES").performClick()
        // Restored rails are below the fold again — a lazy feed does not
        // compose them until they scroll into view. Series first (it rides
        // above Movies), then Movies.
        scrollToText("Series Rail")
        compose.onNodeWithText("Series Rail").assertExists()
        scrollToText("Movies Rail")
        compose.onNodeWithText("Movies Rail").assertExists()
    }

    @Test
    fun filterEmptyStateOffersShowAll() {
        compose.setContent {
            RaddStreamTheme { HomeContent(state = filterState(), heroAutoplay = false) }
        }
        compose.onNodeWithText("ANIME").performClick()
        compose.onNodeWithText("Series Rail").assertDoesNotExist()
        compose.onNodeWithText("Movies Rail").assertDoesNotExist()
        // Lazy feed: the empty state is not composed until it scrolls into
        // view, so bring it into view before scrolling it on screen.
        scrollToText("No anime here yet.")
        compose.onNodeWithText("No anime here yet.").performScrollTo().assertIsDisplayed()
        // A click on a node below the fold lands off-viewport and never
        // fires — scroll the button into view first.
        scrollToText("Show all")
        compose.onNodeWithText("Show all").performScrollTo().performClick()
        // Restored rails are below the fold again — bring each into view.
        scrollToText("Series Rail")
        compose.onNodeWithText("Series Rail").assertExists()
        scrollToText("Movies Rail")
        compose.onNodeWithText("Movies Rail").assertExists()
    }

    // ── the hero ──────────────────────────────────────────────────────────

    @Test
    fun heroIsFullBleedCleanArtwork() {
        compose.setContent {
            RaddStreamTheme {
                HomeContent(
                    state = HomeUiState(
                        sections = listOf(
                            HomeSection(
                                key = "recent",
                                title = "Recently added",
                                type = null,
                                items = listOf(
                                    fakePost(1, "Hero Title", "movie"),
                                    fakePost(2, "Second Title", "movie"),
                                ),
                            ),
                        ),
                    ),
                    heroAutoplay = false,
                )
            }
        }
        // Clean hero (user direction, 21:51 PKT 27 Nov 2026): artwork +
        // dots only — no title text, no Watch Now / My List buttons. The
        // words live only in the slide's spoken sentence.
        compose.onNodeWithText("Watch now").assertDoesNotExist()
        compose.onNodeWithText("My list").assertDoesNotExist()
        compose.onNodeWithText("Hero Title").assertDoesNotExist()
        // P1-5: the hero is full-bleed — the slide's art spans edge to
        // edge, so the merged slide node starts at the screen edge itself.
        // The slide is found by its spoken sentence, which starts with the
        // title: the merged node is the whole slide, and its bounds are the
        // art's, not the text's. The match carries ", rating" because the
        // bare title also names the dot indicator ("Slide 1 of 2, Hero
        // Title") and the finder needs exactly one node.
        val slideBounds = compose.onNodeWithContentDescription("Hero Title, rating", substring = true)
            .fetchSemanticsNode().boundsInRoot
        with(compose.density) {
            assertTrue("hero art is not edge-to-edge", slideBounds.left.toDp() == 0.dp)
        }
    }
}
