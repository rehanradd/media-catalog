package com.raddstream.app.ui.screens

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotSelected
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.unit.dp
import androidx.paging.LoadState
import androidx.paging.LoadStates
import androidx.paging.PagingData
import androidx.paging.compose.collectAsLazyPagingItems
import com.raddstream.app.network.models.Post
import com.raddstream.app.ui.components.PosterCard
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.GenreFilter
import com.raddstream.app.viewmodel.IndustryFilter
import com.raddstream.app.viewmodel.SearchFilters
import com.raddstream.app.viewmodel.SearchSort
import com.raddstream.app.viewmodel.SearchUiState
import com.raddstream.app.viewmodel.TypeGroup
import java.io.IOException
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * UI/UX audit fixes (Nov 2026), Search screen — the behaviours the audit
 * ranked #1–#11, pinned where a test can say something real. Pixels are
 * the Paparazzi goldens' job, not this file's: these tests pin the
 * decisions (which actions the error state offers, that the suggestion is
 * a chip, that the Filters action never wears a selection fill, that
 * "Complete series" is a switch, that Language shows chips, that Reset is
 * a button) and the touch targets.
 *
 * Audit #1, #5 and #6 are APP-07's (`SearchNoResultsContent` on branch
 * muse/phase4-app07-search-noresults-20261124) and are pinned by its
 * SearchNoResultsTest, not here.
 */
@RunWith(RobolectricTestRunner::class)
class SearchAuditFixesTest {

    @get:Rule
    val compose = createComposeRule()

    private fun post(id: Int, title: String, contentType: String = "movie") = Post(
        id = id,
        title = title,
        cleanTitle = title,
        year = 2023,
        contentType = contentType,
        posterUrl = null,
        imdbRating = "7.0",
        genres = "Action",
        industry = "bollywood",
        language = "Hindi",
    )

    private val idle = LoadState.NotLoading(endOfPaginationReached = false)

    private fun setSearchContent(
        state: SearchUiState,
        groups: List<TypeGroup> = emptyList(),
        pagingData: PagingData<Post> = PagingData.empty(),
        onRunSuggestion: (String) -> Unit = {},
        onShowExactOnly: () -> Unit = {},
        onOpenSettings: () -> Unit = {},
    ) {
        val pagingDataFlow = MutableStateFlow(pagingData)
        compose.setContent {
            RaddStreamTheme {
                val pagingItems = pagingDataFlow.collectAsLazyPagingItems()
                SearchContent(
                    state = state,
                    pagingItems = pagingItems,
                    groups = groups,
                    onRunQuery = {},
                    onRemoveRecent = {},
                    onResetFilters = {},
                    onQueryChanged = {},
                    onShowCloseMatches = {},
                    onShowExactOnly = onShowExactOnly,
                    onRunSuggestion = onRunSuggestion,
                    onPostClick = {},
                    onOpenSettings = onOpenSettings,
                )
            }
        }
    }

    private fun setFilterSheet(
        state: SearchUiState = SearchUiState(),
        onSelectType: (String?) -> Unit = {},
    ) {
        compose.setContent {
            RaddStreamTheme {
                Box(Modifier.size(width = 360.dp, height = 800.dp)) {
                    FilterSheetBody(
                        state = state,
                        onSelectType = onSelectType,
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

    // ── Audit #2: the fallback poster shows no monogram, the caption the title ──

    @Test
    fun fallbackPosterShowsNoMonogramCaptionCarriesTitle() {
        compose.setContent {
            RaddStreamTheme {
                PosterCard(
                    post = post(1, "Jawan"),
                    modifier = Modifier.width(180.dp),
                )
            }
        }
        // The title appears exactly once — the caption below the poster.
        // Before the fix the fallback painted it a second time in-card.
        val titleNodes = compose.onAllNodesWithText("Jawan", useUnmergedTree = true)
            .fetchSemanticsNodes()
        assertEquals("Title must appear once (caption only)", 1, titleNodes.size)
        // Video audit issue 32 (Nov 2026): the fallback paints no monogram
        // any more — the branded placeholder (mark only), never "JA".
        compose.onNodeWithText("JA", useUnmergedTree = true).assertDoesNotExist()
    }

    // ── Audit #3: the error state names Settings in plain words and opens it ──

    @Test
    fun errorStateOffersOpenSettingsAndNoAddressJargon() {
        var settingsOpened = false
        setSearchContent(
            state = SearchUiState(query = "jwan", hasSearched = true),
            pagingData = PagingData.empty(
                sourceLoadStates = LoadStates(
                    refresh = LoadState.Error(IOException("Unable to resolve host")),
                    prepend = idle,
                    append = idle,
                ),
            ),
            onOpenSettings = { settingsOpened = true },
        )
        compose.onNodeWithText("We couldn't reach the catalog. Check the connection in Settings.")
            .assertIsDisplayed()
        compose.onNodeWithText("address", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Retry").assertIsDisplayed()
        compose.onNodeWithText("Open Settings").performClick()
        assertTrue("Open Settings must call onOpenSettings", settingsOpened)
    }

    // ── Audit #4 (P1-11): one inline fuzzy banner, not three recovery paths ──

    @Test
    fun fuzzyAnswerShowsOneBannerWithAnInlineExactLink() {
        var exactOnly = false
        val groups = listOf(
            TypeGroup("Movies", "movie", listOf(post(1, "Jawan"), post(2, "Salaar"))),
            TypeGroup("Series", "series", listOf(post(5, "Money Heist", "series"))),
        )
        setSearchContent(
            state = SearchUiState(
                query = "jwan",
                serverTotal = 3,
                hasSearched = true,
                didYouMean = "jawan",
                isFuzzy = true,
            ),
            groups = groups,
            pagingData = PagingData.from(
                data = listOf(post(1, "Jawan"), post(2, "Salaar"), post(5, "Money Heist", "series")),
                sourceLoadStates = LoadStates(refresh = idle, prepend = idle, append = idle),
            ),
            onRunSuggestion = { },
            onShowExactOnly = { exactOnly = true },
        )
        // The one banner names the query and the recovery, in one place.
        val banner = compose.onNodeWithTag(FuzzyBannerTag)
        banner.performScrollTo()
        banner.assertIsDisplayed()
        compose.onNodeWithText("No exact match for \"jwan\". Showing close titles — ", substring = true)
            .assertIsDisplayed()
        // The two retired paths are gone: no did-you-mean chip, no
        // "Show exact matches only" button, and no result count line.
        compose.onNodeWithText("Did you mean jawan?").assertDoesNotExist()
        compose.onNodeWithText("Show exact matches only").assertDoesNotExist()
        compose.onNodeWithText("Showing 3 of 3 results").assertDoesNotExist()
        // SR-2: the inline link is a proper 48dp TextButton now — the
        // bare clickable Text it replaced had no minimum touch height.
        // The tag is unchanged, so the tap still lands on the same node.
        compose.onNodeWithTag(FuzzyBannerExactLinkTag).performClick()
        assertTrue("The banner's TextButton must show exact matches only", exactOnly)
    }

    // ── Audit #7: the Filters action never wears the selected fill ──

    @Test
    fun filtersActionIsNeverSelectedWhileTypeChipsAre() {
        compose.setContent {
            RaddStreamTheme {
                Box(Modifier.size(width = 360.dp, height = 120.dp)) {
                    FilterRail(
                        state = SearchUiState(
                            filters = SearchFilters(
                                type = "movie",
                                genre = GenreFilter.ACTION,
                                industry = IndustryFilter.BOLLYWOOD,
                            ),
                            sort = SearchSort.HIGHEST_IMDB,
                        ),
                        onSelectType = {},
                        onOpenFilters = {},
                    )
                }
            }
        }
        // Three filters active — and the action still reads as an action.
        compose.onNodeWithContentDescription("Filters, 3 active").assertIsNotSelected()
        // The selected type chip keeps its fill; the contrast is the point.
        compose.onNodeWithText("Movies").assertIsSelected()
    }

    // ── Audit #8: the rail's right-edge fade is wide enough to read ──
    // Re-rate 8 (Nov 2026): the 48dp fade still left the cut chip
    // legible at rest, so the ramp was steepened (80% background at 30%,
    // full at 60%) WITHIN the pinned 48dp width — the width itself must
    // not move (a 64dp strip was tried and reverted).
    //
    // Screenshot pass 3 (30 Nov 2026): the fixed width is gone. The
    // pass's screenshots show the 48dp strip only dimming the cut chip's
    // tail while its first glyphs ("KPO", "A…") sat left of the strip,
    // fully legible. The fade is dynamic now ([endFadeWidthPx]): it
    // starts a peek past the last whole chip and covers the partial chip
    // to the edge, so its width is whatever the partial chip needs —
    // never the old fixed 48dp. This test pins the new rule on the real
    // rail: the fade exists, it is narrower than the old strip (the last
    // chip here is short, so the dynamic width stays under 48dp), and it
    // covers to the ROW's right edge — the row is weight(1f) beside the
    // Filters button inside a 16dp-padded column, so its edge is NOT the
    // 360dp box edge (an earlier draft asserted 360dp and failed by
    // exactly that padding). The arithmetic itself is pinned by the pure
    // [endFadeWidthPx] tests in ScrollingChipRowTest.

    @Test
    fun railFadeIsDynamicNotFixed48dpWide() {
        compose.setContent {
            RaddStreamTheme {
                Box(Modifier.size(width = 360.dp, height = 120.dp)) {
                    FilterRail(state = SearchUiState(), onSelectType = {}, onOpenFilters = {})
                }
            }
        }
        val row = compose.onNodeWithTag(FilterRailRowTag)
            .fetchSemanticsNode().boundsInRoot
        val fade = compose.onNodeWithTag(FilterRailFadeTag)
            .fetchSemanticsNode().boundsInRoot
        with(compose.density) {
            val width = fade.width.toDp()
            assertTrue(
                "Fade must be present and narrower than the old fixed 48dp strip, was $width",
                width in 1.dp..48.dp,
            )
            assertTrue(
                "Fade must cover to the row's right edge",
                kotlin.math.abs(fade.right - row.right) < 2f,
            )
        }
    }

    // ── Audit #9: "Complete series" is a switch refining Series ──

    @Test
    fun completeSeriesSwitchSelectsCompleteSeason() {
        var selected: String? = null
        setFilterSheet(onSelectType = { selected = it })
        val switch = compose.onNodeWithContentDescription("Complete series only")
        switch.assertIsOff()
        switch.performClick()
        assertEquals("complete_season", selected)
    }

    @Test
    fun completeSeriesOnKeepsSeriesChipSelected() {
        setFilterSheet(state = SearchUiState(filters = SearchFilters(type = "complete_season")))
        compose.onNodeWithContentDescription("Complete series only").assertIsOn()
        compose.onNodeWithText("Series").assertIsSelected()
        // No fifth chip in the Type grid any more — the lone wrapped row is gone.
        compose.onNodeWithText("Complete series").assertDoesNotExist()
    }

    // ── Audit #10: Language shows chips, like every other section ──

    @Test
    fun languageChipsAreVisibleWithoutExpanding() {
        setFilterSheet()
        compose.onNodeWithText("Language").assertExists()
        compose.onNodeWithText("Hindi · हिन्दी").assertExists()
        // The collapsed dropdown header is gone.
        compose.onNodeWithContentDescription("Language: All").assertDoesNotExist()
    }

    // ── Audit #11: Reset is a real button on the 48dp floor ──

    @Test
    fun resetIsAButtonOnTheTouchFloor() {
        setFilterSheet()
        val reset = compose.onNodeWithText("Reset")
        reset.assertIsDisplayed()
        val resetBounds = reset.fetchSemanticsNode().boundsInRoot
        with(compose.density) {
            assertTrue("Reset below 48dp touch height", resetBounds.height.toDp() >= 48.dp)
        }
        compose.onNodeWithText("Apply").assertIsDisplayed()
    }
}
