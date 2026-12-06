package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.Post
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Gap A5: the Home cache round-trips through JSON, never caches a panel
 * rail, and never lets a corrupt payload blank Home.
 */
class HomeCacheTest {

    private fun post(id: Int) = Post(id = id, title = "Title $id")

    private fun sections() = listOf(
        HomeSection(key = "recent", title = "Recently added", type = null, items = listOf(post(1), post(2))),
        HomeSection(key = "movie", title = "Movies", type = "movie", items = emptyList()),
        HomeSection(
            key = "panel:hero",
            title = "Hero",
            type = null,
            items = listOf(post(9)),
            panelManaged = true,
        ),
    )

    @Test
    fun `encode then decode returns the same rows`() {
        val json = encodeHomeCache(sections(), updatedAtMs = 1_000L)
        val decoded = decodeHomeCache(json)

        assertEquals(1_000L, decoded?.updatedAtMs)
        assertEquals(listOf("recent", "movie"), decoded?.sections?.map { it.key })
        assertEquals(listOf(1, 2), decoded?.sections?.firstOrNull()?.items?.map { it.id })
    }

    @Test
    fun `panel managed sections are never cached`() {
        val decoded = decodeHomeCache(encodeHomeCache(sections(), updatedAtMs = 1_000L))

        assertTrue(decoded?.sections?.none { it.key == "panel:hero" } == true)
    }

    @Test
    fun `corrupt json decodes to null`() {
        assertNull(decodeHomeCache("{not json"))
        assertNull(decodeHomeCache(""))
    }

    @Test
    fun `empty sections decode to null`() {
        assertNull(decodeHomeCache(encodeHomeCache(emptyList(), updatedAtMs = 1_000L)))
    }

    @Test
    fun `restored sections are not loading`() {
        val decoded = decodeHomeCache(encodeHomeCache(sections(), updatedAtMs = 1_000L)!!)!!
        val restored = restoreHomeSections(decoded)

        assertEquals(listOf("recent", "movie"), restored.map { it.key })
        assertTrue(restored.none { it.loading })
        assertEquals(listOf(1, 2), restored.first().items.map { it.id })
    }

    @Test
    fun `industry filter survives home cache round-trip`() {
        val regional = listOf(
            HomeSection(
                key = "bollywood",
                title = "Bollywood",
                type = null,
                industry = "bollywood",
                items = listOf(post(5)),
            ),
        )
        val decoded = decodeHomeCache(encodeHomeCache(regional, updatedAtMs = 2_000L))!!
        val restored = restoreHomeSections(decoded)

        assertEquals("bollywood", restored.single().industry)
    }

    @Test
    fun `seeded sections are never cached`() {
        val seeded = restoreSeedSections(
            decodeHomeCache(encodeHomeCache(sections(), updatedAtMs = 1_000L))!!,
        )

        assertTrue(seeded.all { it.seeded })
        assertNull(decodeHomeCache(encodeHomeCache(seeded, updatedAtMs = 2_000L)))
    }

    @Test
    fun `restored seed sections keep their rows and are not loading`() {
        val decoded = decodeHomeCache(encodeHomeCache(sections(), updatedAtMs = 1_000L))!!
        val restored = restoreSeedSections(decoded)

        assertEquals(listOf("recent", "movie"), restored.map { it.key })
        assertTrue(restored.all { it.seeded })
        assertTrue(restored.none { it.loading })
        assertEquals(listOf(1, 2), restored.first().items.map { it.id })
    }

    @Test
    fun `a live section next to a seeded one caches only the live one`() {
        val seeded = restoreSeedSections(
            decodeHomeCache(encodeHomeCache(sections(), updatedAtMs = 1_000L))!!,
        )
        val live = HomeSection(
            key = "series",
            title = "Series",
            type = "series",
            items = listOf(post(7)),
        )
        val decoded = decodeHomeCache(encodeHomeCache(seeded + live, updatedAtMs = 2_000L))

        assertEquals(listOf("series"), decoded?.sections?.map { it.key })
    }

    @Test
    fun `a cached Because you watch restores hidden, never as a rail`() {
        // Sweep (7 Dec 2026): the merge folds "Because you watch" into
        // "For you" — a cache written before the merge must not resurrect
        // it as a second personalised rail on a cold start.
        val because = HomeSection(
            key = BECAUSE_YOU_WATCH_KEY,
            title = "Because you watch",
            type = null,
            relatedWorkId = 42,
            items = listOf(post(3)),
        )
        val decoded = decodeHomeCache(encodeHomeCache(sections() + because, updatedAtMs = 3_000L))!!
        val restored = restoreHomeSections(decoded)

        val restoredBecause = restored.single { it.key == BECAUSE_YOU_WATCH_KEY }
        assertTrue(restoredBecause.hidden)
        // …and the visible gate drops it, while the rows stay in the
        // state for the "For you" ranker's pool.
        val state = HomeUiState(sections = restored)
        assertTrue(state.visibleSections.none { it.key == BECAUSE_YOU_WATCH_KEY })
        assertTrue(state.sections.single { it.key == BECAUSE_YOU_WATCH_KEY }.items.map { it.id } == listOf(3))
    }

    @Test
    fun `a hidden section never renders but stays in state`() {
        val state = HomeUiState(
            sections = listOf(
                HomeSection(key = "recent", title = "Recently added", type = null, items = listOf(post(1))),
                HomeSection(
                    key = BECAUSE_YOU_WATCH_KEY,
                    title = "Because you watch",
                    type = null,
                    relatedWorkId = 42,
                    items = listOf(post(2)),
                    hidden = true,
                ),
            ),
        )

        assertEquals(listOf("recent"), state.visibleSections.map { it.key })
        assertEquals(listOf(2), state.sections.single { it.hidden }.items.map { it.id })
    }
}
