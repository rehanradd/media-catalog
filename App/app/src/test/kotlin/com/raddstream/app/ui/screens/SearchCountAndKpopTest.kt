package com.raddstream.app.ui.screens

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertDoesNotExist
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.dp
import androidx.paging.LoadState
import androidx.paging.PagingData
import androidx.paging.compose.collectAsLazyPagingItems
import com.raddstream.app.network.models.Post
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.SearchFilters
import com.raddstream.app.viewmodel.SearchUiState
import com.raddstream.app.viewmodel.TypeGroup
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * SR-2 + SR-3 + SR-4 (Dec 2026): the fuzzy banner's exact action is a
 * 48dp TextButton, the "N results" line is back and pinned to the first
 * page's total, and K-pop discovery sections carry no "See all" that
 * would open the wrong scope.
 *
 * Runs on the JVM under Robolectric because this project has no emulator
 * image. Requires an x86_64 runner (robolectric/robolectric#9166).
 */
@RunWith(RobolectricTestRunner::class)
class SearchCountAndKpopTest {

    @get:Rule
    val compose = createComposeRule()

    private fun samplePost(id: Int, title: String) = Post(
        id = id,
        title = title,
        cleanTitle = title,
        year = 2024,
        contentType = "series",
        posterUrl = null,
    )

    private fun idlePaging(vararg posts: Post) = PagingData.from(
        posts.toList(),
        sourceLoadStates = androidx.paging.LoadStates(
            refresh = LoadState.NotLoading(endOfPaginationReached = true),
            prepend = LoadState.NotLoading(endOfPaginationReached = true),
            append = LoadState.NotLoading(endOfPaginationReached = true),
        ),
    )

    private fun setSearchContent(state: SearchUiState, groups: List<TypeGroup>) {
        val flow = MutableStateFlow(idlePaging(*groups.flatMap { it.items }.toTypedArray()))
        compose.setContent {
            RaddStreamTheme {
                Box(Modifier.size(width = 360.dp, height = 1000.dp)) {
                    val pagingItems = flow.collectAsLazyPagingItems()
                    SearchContent(
                        state = state,
                        pagingItems = pagingItems,
                        groups = groups,
                        onRunQuery = {},
                        onRemoveRecent = {},
                        onResetFilters = {},
                        onQueryChanged = {},
                        onShowCloseMatches = {},
                        onShowExactOnly = {},
                        onRunSuggestion = {},
                        onPostClick = {},
                    )
                }
            }
        }
    }

    @Test
    fun `the count line reads the first page total`() {
        setSearchContent(
            state = SearchUiState(
                query = "dune",
                hasSearched = true,
                firstPageTotal = 52,
            ),
            groups = listOf(
                TypeGroup("Movies", "movie", listOf(samplePost(1, "Dune"))),
            ),
        )
        compose.onNodeWithTag(SearchResultCountTag).assertIsDisplayed()
        compose.onNodeWithText("52 results").assertIsDisplayed()
    }

    @Test
    fun `a capped total says so instead of pretending the cap is the answer`() {
        setSearchContent(
            state = SearchUiState(
                query = "a",
                hasSearched = true,
                firstPageTotal = 1000,
                totalCapped = true,
            ),
            groups = listOf(
                TypeGroup("Movies", "movie", listOf(samplePost(1, "Dune"))),
            ),
        )
        compose.onNodeWithText("1,000+ results").assertIsDisplayed()
    }

    @Test
    fun `no count line before the first page lands`() {
        setSearchContent(
            state = SearchUiState(
                query = "dune",
                hasSearched = true,
                firstPageTotal = 0,
            ),
            groups = listOf(
                TypeGroup("Movies", "movie", listOf(samplePost(1, "Dune"))),
            ),
        )
        compose.onNodeWithTag(SearchResultCountTag).assertDoesNotExist()
    }

    @Test
    fun `the fuzzy exact action is a 48dp touch target`() {
        var exactOnly = false
        val flow = MutableStateFlow(idlePaging(samplePost(1, "One Piece")))
        compose.setContent {
            RaddStreamTheme {
                Box(Modifier.size(width = 360.dp, height = 1000.dp)) {
                    val pagingItems = flow.collectAsLazyPagingItems()
                    SearchContent(
                        state = SearchUiState(
                            query = "one peice",
                            hasSearched = true,
                            firstPageTotal = 1,
                            isFuzzy = true,
                        ),
                        pagingItems = pagingItems,
                        groups = listOf(
                            TypeGroup("Series", "series", listOf(samplePost(1, "One Piece"))),
                        ),
                        onRunQuery = {},
                        onRemoveRecent = {},
                        onResetFilters = {},
                        onQueryChanged = {},
                        onShowCloseMatches = {},
                        onShowExactOnly = { exactOnly = true },
                        onRunSuggestion = {},
                        onPostClick = {},
                    )
                }
            }
        }
        compose.onNodeWithTag(FuzzyBannerExactLinkTag)
            .assertHeightIsAtLeast(48.dp)
        compose.onNodeWithTag(FuzzyBannerExactLinkTag).performClick()
        assertTrue("The banner's exact action must show exact matches only", exactOnly)
    }

    @Test
    fun `kpop discovery sections carry no See all`() {
        setSearchContent(
            state = SearchUiState(
                filters = SearchFilters(type = "kpop"),
                trending = listOf(samplePost(1, "Dune")),
                recommended = listOf(samplePost(2, "Oppenheimer")),
                discoveryLoading = false,
            ),
            groups = emptyList(),
        )
        compose.onNodeWithText("Trending now").assertIsDisplayed()
        compose.onNodeWithText("For you").assertIsDisplayed()
        compose.onNodeWithTag(SeeAllTrendingTag).assertDoesNotExist()
        compose.onNodeWithTag(SeeAllRecommendedTag).assertDoesNotExist()
    }

    @Test
    fun `other types keep their discovery See all`() {
        var browsed = false
        val flow = MutableStateFlow(idlePaging())
        compose.setContent {
            RaddStreamTheme {
                Box(Modifier.size(width = 360.dp, height = 1000.dp)) {
                    val pagingItems = flow.collectAsLazyPagingItems()
                    SearchContent(
                        state = SearchUiState(
                            filters = SearchFilters(type = "movie"),
                            trending = listOf(samplePost(1, "Dune")),
                            recommended = listOf(samplePost(2, "Oppenheimer")),
                            discoveryLoading = false,
                        ),
                        pagingItems = pagingItems,
                        groups = emptyList(),
                        onRunQuery = {},
                        onRemoveRecent = {},
                        onResetFilters = {},
                        onQueryChanged = {},
                        onShowCloseMatches = {},
                        onShowExactOnly = {},
                        onRunSuggestion = {},
                        onPostClick = {},
                        onSeeAllTrending = { browsed = true },
                    )
                }
            }
        }
        compose.onNodeWithTag(SeeAllTrendingTag).assertIsDisplayed()
        compose.onNodeWithTag(SeeAllTrendingTag).performClick()
        assertTrue("The movie See-all must still open Browse", browsed)
    }

    @Test
    fun `the count words are pinned without composition`() {
        assertEquals("52 results", resultCountText(52, capped = false))
        assertEquals("1 result", resultCountText(1, capped = false))
        assertEquals("1,000+ results", resultCountText(1000, capped = true))
    }
}
