package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.Post
import com.raddstream.app.ui.screens.nextSort
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * L1 (round 2): the filter chips scope the list — All / Movies / Series.
 * Movies is the MOVIE work type; Series is the whole series family
 * (series + seasons + anime). Anything the wire calls documentary, sport
 * or music video fits neither Movies nor Series and shows only under All.
 *
 * NV-2 (Dec 2026): the Downloads chip is gone — it duplicated the
 * Downloads tab. The downloaded badge on a tile is covered by
 * MyListMockupScreenTest.downloadedTileWearsTheBadge, not by a filter.
 */
class MyListFilterTest {

    private fun post(id: Int, contentType: String, isAnimated: Boolean? = null) = Post(
        id = id,
        title = "Title $id",
        cleanTitle = "Title $id",
        year = 2024,
        contentType = contentType,
        posterUrl = null,
        isAnimated = isAnimated,
    )

    private val rows = listOf(
        post(1, "movie"),
        post(2, "series"),
        post(3, "complete_season"),
        post(4, "documentary"),
        post(5, "unknown", isAnimated = true),
        post(6, "movie", isAnimated = true),
    )

    @Test
    fun `all returns every title`() {
        assertEquals(listOf(1, 2, 3, 4, 5, 6), filterMyList(rows, MyListFilter.ALL).map { it.id })
    }

    @Test
    fun `movies keeps only movies`() {
        // An animated movie is still a movie — the anime flag only
        // promotes a series-family or unknown row.
        assertEquals(listOf(1, 6), filterMyList(rows, MyListFilter.MOVIES).map { it.id })
    }

    @Test
    fun `series keeps the whole series family`() {
        // Series + complete season + the anime-flagged unknown row; the
        // documentary fits neither chip and shows only under All.
        assertEquals(listOf(2, 3, 5), filterMyList(rows, MyListFilter.SERIES).map { it.id })
    }

    @Test
    fun `there is no downloads filter any more`() {
        // NV-2 (Dec 2026): the Downloads chip duplicated the Downloads
        // tab, so the enum carries only the three scopes.
        assertEquals(
            listOf(MyListFilter.ALL, MyListFilter.MOVIES, MyListFilter.SERIES),
            MyListFilter.entries.toList(),
        )
    }

    @Test
    fun `sort button cycles recently added, title, unwatched first`() {
        assertEquals(ListSort.TITLE, nextSort(ListSort.RECENT))
        assertEquals(ListSort.UNWATCHED, nextSort(ListSort.TITLE))
        assertEquals(ListSort.RECENT, nextSort(ListSort.UNWATCHED))
    }
}
