package com.raddstream.app.ui.screens

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.SearchSort
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * BR-3 (Dec 2026): the Browse sort row — every sort the grid offers is
 * a chip, and tapping one reports the sort back.
 *
 * Runs on the JVM under Robolectric because this project has no emulator
 * image. Requires an x86_64 runner (robolectric/robolectric#9166).
 */
@RunWith(RobolectricTestRunner::class)
class BrowseSortRowTest {

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun `every sort is a chip and a tap reports it back`() {
        var selected: SearchSort? = null
        compose.setContent {
            RaddStreamTheme {
                BrowseSortRow(
                    sorts = SearchSort.entries,
                    selectedSort = "newest",
                    onSelectSort = { selected = it },
                )
            }
        }
        compose.onNodeWithTag(BrowseSortRowTag).assertIsDisplayed()
        compose.onNodeWithText("Newest").assertIsDisplayed()
        compose.onNodeWithText("Most versions").assertIsDisplayed()
        compose.onNodeWithText("Highest IMDb").assertIsDisplayed()
        compose.onNodeWithText("Title A–Z").assertIsDisplayed()
        compose.onNodeWithTag("browseSortChip:title").performClick()
        assertEquals(SearchSort.TITLE, selected)
    }
}
