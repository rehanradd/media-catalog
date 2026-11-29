package com.raddstream.app.ui.screens

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.LiveTvViewModel
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * No-way-back (Nov 2026): Live TV is a route, not a tab, so the bottom
 * bar never renders here — the top bar must carry the way back, the same
 * house glyph every other non-tab screen uses. The user found this on
 * build 2347 on Revyl: only the phone's system back button got him out.
 * The arrow renders only when a back action is wired; without one (the
 * Paparazzi previews) there is no icon, so the goldens do not move.
 */
@RunWith(RobolectricTestRunner::class)
class LiveTvBackButtonTest {

    @get:Rule
    val compose = createComposeRule()

    private fun content(onBackClick: (() -> Unit)?) {
        compose.setContent {
            RaddStreamTheme {
                LiveTvContent(
                    state = LiveTvViewModel.UiState(isLoading = false),
                    onRefresh = {},
                    onQueryChanged = {},
                    onCategorySelected = {},
                    onFavouritesSelected = {},
                    onToggleFavorite = {},
                    onChannelClick = {},
                    onBackClick = onBackClick,
                )
            }
        }
        compose.waitForIdle()
    }

    @Test
    fun backArrowRendersAndFiresWhenBackIsWired() {
        var backClicks = 0
        content(onBackClick = { backClicks++ })
        compose.onNodeWithContentDescription("Back").assertIsDisplayed()
        compose.onNodeWithContentDescription("Back").performClick()
        assertEquals(1, backClicks)
    }

    @Test
    fun noBackArrowWhenBackIsNotWired() {
        content(onBackClick = null)
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()
    }

    // The NavGraph wiring, in the PlayerBackExitTest pattern: the graph
    // is too big to render in a unit test, so the wiring is pinned over
    // the source itself — the Live TV route must hand the screen the
    // same pop every other non-tab screen gets.
    private val navGraphSource: String by lazy {
        var dir: File? = File("").absoluteFile
        while (dir != null) {
            if (File(dir, "brand.properties").isFile) {
                return@lazy File(
                    dir,
                    "App/app/src/main/kotlin/com/raddstream/app/ui/navigation/NavGraph.kt",
                ).readText()
            }
            dir = dir.parentFile
        }
        error("brand.properties not found above ${File("").absolutePath}")
    }

    @Test
    fun navGraphWiresLiveTvBackToPopBackStack() {
        val routeStart = navGraphSource.indexOf("composable(Screen.LiveTv.route)")
        assertTrue("NavGraph no longer registers the Live TV route", routeStart >= 0)
        val blockEnd = navGraphSource.indexOf("composable(", routeStart + 1)
        assertTrue("No composable follows the Live TV route", blockEnd > routeStart)
        val block = navGraphSource.substring(routeStart, blockEnd)
        assertTrue(
            "Live TV must wire onBackClick to popBackStack — the in-app way back",
            block.contains("onBackClick = { navController.popBackStack() }"),
        )
    }
}
