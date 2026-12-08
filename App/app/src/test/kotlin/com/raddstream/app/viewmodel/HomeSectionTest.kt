package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.Post
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * H10 (2027 Home fix, round 2): which rails get a "See all" — Browse
 * reproduces the rail's order, or the rail gets none.
 */
class HomeSectionTest {

    private fun section(
        sort: String? = null,
        relatedWorkId: Int? = null,
        forYou: Boolean = false,
    ) = HomeSection(
        key = "k",
        title = "T",
        type = null,
        sort = sort,
        relatedWorkId = relatedWorkId,
        forYou = forYou,
    )

    @Test
    fun unsortedRailHasABrowseEquivalent() {
        assertTrue(section().browseEquivalent)
    }

    @Test
    fun trendingRailHasABrowseEquivalent() {
        assertTrue(section(sort = "trending").browseEquivalent)
    }

    @Test
    fun otherSortHasNoBrowseEquivalent() {
        assertFalse(section(sort = "rating").browseEquivalent)
    }

    @Test
    fun relatedRailHasNoBrowseEquivalent() {
        assertFalse(section(relatedWorkId = 42).browseEquivalent)
        assertFalse(section(sort = "trending", relatedWorkId = 42).browseEquivalent)
    }

    @Test
    fun forYouRailHasNoBrowseEquivalent() {
        assertFalse(section(forYou = true).browseEquivalent)
        assertFalse(section(sort = "trending", forYou = true).browseEquivalent)
    }

    /**
     * S-2 (Dec 2026): in kids mode the filter must keep a rail's own
     * instance when it removes nothing — the unconditional copy gave
     * every rail a new object on every state emission, so every rail
     * recomposed on every arrival. A rail recomposes only when its own
     * rows actually change now.
     */
    @Test
    fun kidsModeKeepsSectionInstanceWhenNothingIsFiltered() {
        val kidPost = Post(id = 1, title = "Toy Story", genres = "Animation")
        val rail = section().copy(items = listOf(kidPost))
        val state = HomeUiState(sections = listOf(rail), kidsMode = true)
        assertSame(rail, state.visibleSections.first())
    }

    @Test
    fun kidsModeDropsNonKidTitles() {
        val kidPost = Post(id = 1, title = "Toy Story", genres = "Animation")
        val adultPost = Post(id = 2, title = "Scary", genres = "Horror")
        val rail = section().copy(items = listOf(kidPost, adultPost))
        val state = HomeUiState(sections = listOf(rail), kidsMode = true)
        val visible = state.visibleSections.first()
        assertNotSame(rail, visible)
        assertEquals(listOf(kidPost), visible.items)
    }
}
