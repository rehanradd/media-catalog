package com.raddstream.app.ui.screens

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import com.raddstream.app.network.models.Post
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.AccountOverviewUiState
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Screenshot pass 2, issue 10 (30 Nov 2026): the Dashboard was a
 * membership card and a door — no Library, no My List. It now previews
 * the saved titles the device already holds: a poster rail with a See
 * all into the full list, and — when nothing is saved yet — the same
 * empty copy and Browse way out My List itself shows.
 */
@RunWith(RobolectricTestRunner::class)
class DashboardMyListTest {

    @get:Rule
    val compose = createComposeRule()

    private fun savedPost(id: Int, title: String) = Post(id = id, title = title)

    private fun content(state: AccountOverviewUiState) {
        compose.setContent {
            RaddStreamTheme {
                DashboardContent(
                    state = state,
                    onBackClick = {},
                    onOpenProfile = {},
                    onOpenVipUpgrade = {},
                    onOpenMyList = {},
                    onPostClick = {},
                    onBrowseClick = {},
                )
            }
        }
    }

    @Test
    fun myListSectionShowsSavedPostersWithSeeAll() {
        content(
            AccountOverviewUiState(
                signedIn = true,
                myList = listOf(
                    savedPost(id = 1, title = "Jawan"),
                    savedPost(id = 2, title = "Money Heist"),
                ),
            ),
        )
        compose.onNodeWithText("My List").performScrollTo().assertIsDisplayed()
        // Pin the MERGED tile by its contentDescription sentence
        // (the PosterCardTitleCleanupTest pattern): PosterCard merges
        // the title into the tile's semantics and clears the painted
        // title row, so the unmerged title node is composed below the
        // fold but never displayed — scrolling to it cannot land it.
        // A bare Post carries no year/type/rating/badges, so the tile's
        // sentence is exactly the title.
        compose.onNodeWithContentDescription("Jawan").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Money Heist").performScrollTo().assertIsDisplayed()
        // The See all speaks its section, so a screen reader can tell it
        // from any other See all on the way here.
        compose.onNodeWithContentDescription("See all My List").performScrollTo().assertIsDisplayed()
        // The empty state's way out must not show beside real posters.
        compose.onNodeWithText("Browse Titles").assertDoesNotExist()
    }

    @Test
    fun emptyMyListShowsTheBrowseWayOut() {
        content(AccountOverviewUiState(signedIn = true, myList = emptyList()))
        compose.onNodeWithText("My List").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Tap the heart on any title to save it here.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Browse Titles").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("See all My List").assertDoesNotExist()
    }
}
