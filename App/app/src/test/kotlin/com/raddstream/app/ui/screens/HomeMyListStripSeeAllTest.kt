package com.raddstream.app.ui.screens

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import com.raddstream.app.network.models.Post
import com.raddstream.app.ui.theme.RaddStreamTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * NV-1 (Dec 2026): the Home My List strip's "See all" — the door to the
 * full My List from the screen that previews it. The strip renders its
 * entrance only in inspection mode in tests (see PaparazziPreviewTest),
 * so both cases render under it.
 */
@RunWith(RobolectricTestRunner::class)
class HomeMyListStripSeeAllTest {

    @get:Rule
    val compose = createComposeRule()

    private fun post(id: Int = 1, title: String = "Jawan") = Post(
        id = id,
        title = title,
        cleanTitle = title,
        year = 2023,
        contentType = "movie",
        workRef = "work:$title",
    )

    @Test
    fun seeAllShowsAndFiresWhenWired() {
        var clicks = 0
        compose.setContent {
            RaddStreamTheme {
                CompositionLocalProvider(LocalInspectionMode provides true) {
                    MyListStrip(
                        savedPosts = listOf(post()),
                        continueWatching = emptyList(),
                        onPostClick = {},
                        onSeeAll = { clicks++ },
                    )
                }
            }
        }
        compose.onNodeWithContentDescription("See all My List")
            .assertIsDisplayed()
            .performClick()
        assertEquals(1, clicks)
    }

    @Test
    fun noSeeAllWithoutAHandler() {
        compose.setContent {
            RaddStreamTheme {
                CompositionLocalProvider(LocalInspectionMode provides true) {
                    MyListStrip(
                        savedPosts = listOf(post()),
                        continueWatching = emptyList(),
                        onPostClick = {},
                    )
                }
            }
        }
        compose.onNodeWithContentDescription("See all My List").assertDoesNotExist()
    }
}
