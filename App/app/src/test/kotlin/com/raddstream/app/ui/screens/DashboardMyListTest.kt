package com.raddstream.app.ui.screens

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import com.raddstream.app.network.models.Post
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.AccountOverviewUiState
import org.junit.Assert.assertTrue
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
        // Screenshot pass 3 (30 Nov 2026): "My List" now reads twice —
        // the Library door and the section header — so the header is
        // pinned by count, not by a single node.
        compose.onAllNodesWithText("My List").assertCountEquals(2)
        // Pin the MERGED tile by its contentDescription sentence
        // (the PosterCardTitleCleanupTest pattern): PosterCard merges
        // the title into the tile's semantics and clears the painted
        // title row, so the unmerged title node is composed below the
        // fold but never displayed — scrolling to it cannot land it.
        // A bare Post carries no year/type/rating/badges, so the tile's
        // sentence is exactly the title.
        //
        // Screenshot pass 4 (1 Dec 2026), fresh diagnosis from the
        // attempt-5 job log (run 46406203133, job 141805066936): the
        // pass-3 scroll theory was wrong in DIRECTION. "See all My List"
        // sits in the section header ABOVE the rail, so scrolling to it
        // lands it at the viewport's bottom edge with the rail still
        // below the fold — the Jawan tile never becomes displayed, and
        // no re-attempt of that target can fix it. The scroll target
        // must be a column child BELOW the rail: "Your profile" is the
        // last element in this column, so scrolling to it pulls the
        // whole rail into view. The See-all is then asserted by
        // scrolling back to it (it may have ridden off the top edge),
        // not by assuming it stayed visible.
        compose.onNodeWithText("Your profile").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Jawan").assertIsDisplayed()
        compose.onNodeWithContentDescription("Money Heist").assertIsDisplayed()
        // The See all speaks its section, so a screen reader can tell it
        // from any other See all on the way here.
        compose.onNodeWithContentDescription("See all My List").performScrollTo().assertIsDisplayed()
        // The empty state's way out must not show beside real posters.
        compose.onNodeWithText("Browse Titles").assertDoesNotExist()
    }

    @Test
    fun emptyMyListShowsTheBrowseWayOut() {
        content(AccountOverviewUiState(signedIn = true, myList = emptyList()))
        // Screenshot pass 3 (30 Nov 2026): "My List" now reads twice —
        // the Library door and the section header — so the header is
        // pinned by count, not by a single node.
        compose.onAllNodesWithText("My List").assertCountEquals(2)
        compose.onNodeWithText("Tap the heart on any title to save it here.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Browse Titles").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("See all My List").assertDoesNotExist()
    }

    @Test
    fun librarySectionShowsThreeDoorsWithCounts() {
        // Screenshot pass 3, issue 10 (30 Nov 2026): the Dashboard was
        // a membership card plus a My List preview — no Library. The
        // section groups the three doors to the viewer's own stuff with
        // live counts: 1 saved title, 2 downloads, 5 history entries.
        content(
            AccountOverviewUiState(
                signedIn = true,
                myList = listOf(savedPost(id = 1, title = "Jawan")),
                downloadsCount = 2,
                historyCount = 5,
            ),
        )
        compose.onNodeWithText("Library").performScrollTo().assertIsDisplayed()
        compose.onNodeWithTag("library-door-my-list").performScrollTo().assertIsDisplayed()
        doorShowsCount("library-door-my-list", "1")
        compose.onNodeWithTag("library-door-downloads").performScrollTo().assertIsDisplayed()
        doorShowsCount("library-door-downloads", "2")
        compose.onNodeWithTag("library-door-watch-history").performScrollTo().assertIsDisplayed()
        doorShowsCount("library-door-watch-history", "5")
    }

    @Test
    fun librarySectionShowsZeroCountsWhenNothingIsSaved() {
        // A count of 0 reads as an empty library, not a broken one —
        // the doors are always there, even with nothing behind them.
        content(AccountOverviewUiState(signedIn = true))
        compose.onNodeWithText("Library").performScrollTo().assertIsDisplayed()
        doorShowsCount("library-door-my-list", "0")
        doorShowsCount("library-door-downloads", "0")
        doorShowsCount("library-door-watch-history", "0")
    }

    /**
     * One door's count, read from the door row itself: the row is
     * clickable, so it merges its descendants' semantics — the label
     * and the count live as Text on the merged door node, and
     * `onChildren()` finds nothing there (CI 46403577601). The count
     * is matched as a whole word, so a joined "My List 1" and separate
     * ["My List", "1"] entries both read the same.
     */
    private fun doorShowsCount(doorTag: String, count: String) {
        val node = compose.onNodeWithTag(doorTag).fetchSemanticsNode()
        val texts = if (SemanticsProperties.Text in node.config) {
            node.config[SemanticsProperties.Text]
        } else {
            emptyList()
        }
        assertTrue(
            "Door $doorTag must show count $count",
            texts.flatMap { it.text.split(Regex("\\s+")) }.any { it == count },
        )
    }
}
