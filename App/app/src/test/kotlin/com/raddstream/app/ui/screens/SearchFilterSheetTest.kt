package com.raddstream.app.ui.screens

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import androidx.compose.runtime.CompositionLocalProvider
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.SearchUiState
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

@RunWith(RobolectricTestRunner::class)
class SearchFilterSheetTest {

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun stickyFooterRemainsVisibleOnCompactScreenWithLargeFont() {
        compose.setContent {
            CompositionLocalProvider(LocalDensity provides Density(density = 1f, fontScale = 1.3f)) {
                RaddStreamTheme {
                    Box(Modifier.size(width = 320.dp, height = 480.dp)) {
                        FilterSheetBody(
                            state = SearchUiState(),
                            onSelectType = {},
                            onSelectIndustry = {},
                            onSelectGenre = {},
                            onSelectLanguage = {},
                            onSelectQuality = {},
                            onSetIncludedOnly = {},
                            onSelectSort = {},
                            onSetYearRange = { _, _ -> },
                            onResetFilters = {},
                            onDone = {},
                        )
                    }
                }
            }
        }
        compose.onNodeWithText("Reset").assertIsDisplayed()
        compose.onNodeWithText("Apply").assertIsDisplayed()

        val applyBounds = compose.onNodeWithText("Apply").fetchSemanticsNode().boundsInRoot
        val resetBounds = compose.onNodeWithText("Reset").fetchSemanticsNode().boundsInRoot
        with(compose.density) {
            assertTrue("Reset below 48dp touch height", resetBounds.height.toDp() >= 48.dp)
            assertTrue("Apply below 48dp touch height", applyBounds.height.toDp() >= 48.dp)
            assertTrue("Apply clipped past 320dp right edge", applyBounds.right.toDp() <= 320.dp)
        }
    }

    @Test
    fun yearRangeNoteIsPlainWords() {
        // Video audit issue 37 (Nov 2026): the old note — "only the year
        // range applies to the titles already loaded" — confused. The
        // rewrite says the same thing plainly: the year range narrows
        // what is already loaded, the other filters search everything.
        compose.setContent {
            RaddStreamTheme {
                Box(Modifier.size(width = 360.dp, height = 800.dp)) {
                    FilterSheetBody(
                        state = SearchUiState(),
                        onSelectType = {},
                        onSelectIndustry = {},
                        onSelectGenre = {},
                        onSelectLanguage = {},
                        onSelectQuality = {},
                        onSetIncludedOnly = {},
                        onSelectSort = {},
                        onSetYearRange = { _, _ -> },
                        onResetFilters = {},
                        onDone = {},
                    )
                }
            }
        }
        // The note sits below the fold in the sheet's scrolling list —
        // bring it into view before asserting it is displayed.
        compose.onNodeWithText(
            "Year range only narrows the titles already loaded — the other filters search the whole catalog.",
        ).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(
            "Filters narrow the whole catalog — only the year range applies to the titles already loaded.",
        ).assertDoesNotExist()
    }

    @Test
    fun survivesUnboundedParentHeight() {
        // Robo #6 (APK 571): opening the filter sheet crashed the app with
        // "Vertically scrollable component was measured with an infinity
        // maximum height constraints". A scrolling parent hands the sheet
        // body unbounded height — the same constraints the bottom sheet can
        // offer while it sizes itself. The body must render (and keep its
        // footer) instead of throwing during measure. assertExists, not
        // assertIsDisplayed: under unbounded height the footer sits past
        // the viewport fold, which is fine — the crash is the failure.
        // NOTE: assertExists is a member of the node interaction here, NOT
        // an import — `import androidx.compose.ui.test.assertExists` does
        // not resolve in this Compose version (failed CI 580 at compile).
        compose.setContent {
            RaddStreamTheme {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    FilterSheetBody(
                        state = SearchUiState(),
                        onSelectType = {},
                        onSelectIndustry = {},
                        onSelectGenre = {},
                        onSelectLanguage = {},
                        onSelectQuality = {},
                        onSetIncludedOnly = {},
                        onSelectSort = {},
                        onSetYearRange = { _, _ -> },
                        onResetFilters = {},
                        onDone = {},
                    )
                }
            }
        }
        compose.onNodeWithText("Type").assertExists()
        compose.onNodeWithText("Reset").assertExists()
        compose.onNodeWithText("Apply").assertExists()
    }
}
