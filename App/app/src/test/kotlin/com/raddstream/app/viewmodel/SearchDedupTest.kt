package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.Post
import org.junit.Assert.assertEquals
import org.junit.Test

class SearchDedupTest {

    private fun post(
        id: Int,
        title: String,
        cleanTitle: String? = null,
        year: Int? = 2024,
        workRef: String? = null,
        contentType: String = "movie",
        releaseCount: Int = 1,
        sourceCount: Int = 2,
    ) = Post(
        id = id,
        title = title,
        cleanTitle = cleanTitle,
        year = year,
        contentType = contentType,
        workRef = workRef,
        releaseCount = releaseCount,
        sourceCount = sourceCount,
    )

    @Test
    fun `postTitleDedupKey uses workRef when present`() {
        val p1 = post(1, "Inception", workRef = "imdb:tt1375666")
        val p2 = post(2, "Inception 1080p", workRef = "IMDB:TT1375666")
        assertEquals("work:imdb:tt1375666", postTitleDedupKey(p1))
        assertEquals("work:imdb:tt1375666", postTitleDedupKey(p2))
        assertEquals(postTitleDedupKey(p1), postTitleDedupKey(p2))
    }

    @Test
    fun `postTitleDedupKey normalizes cleanTitle and year when workRef missing`() {
        val p1 = post(1, "Spider-Man: No Way Home", cleanTitle = "Spider-Man: No Way Home", year = 2021)
        val p2 = post(2, "Spider-Man No Way Home (2021)", cleanTitle = "Spider-Man No Way Home", year = 2021)
        assertEquals("title:spider man no way home:2021", postTitleDedupKey(p1))
        assertEquals("title:spider man no way home:2021", postTitleDedupKey(p2))
        assertEquals(postTitleDedupKey(p1), postTitleDedupKey(p2))
    }

    @Test
    fun `deduplication preserves the highest sources entry when sorted`() {
        val p1 = post(1, "Dune: Part Two", cleanTitle = "Dune: Part Two", year = 2024, releaseCount = 1, sourceCount = 1)
        val p2 = post(2, "Dune Part Two", cleanTitle = "Dune Part Two", year = 2024, releaseCount = 3, sourceCount = 5)

        val list = listOf(p1, p2)
        val sorted = list.sortedWith(
            compareByDescending<Post> { (it.releaseCount ?: 0) + (it.sourceCount ?: 0) }
                .thenByDescending { it.id },
        )
        val deduped = sorted.distinctBy { postTitleDedupKey(it) }

        assertEquals(1, deduped.size)
        assertEquals(2, deduped.first().id)
        assertEquals(8, (deduped.first().releaseCount ?: 0) + (deduped.first().sourceCount ?: 0))
    }

    @Test
    fun `dedupeDiscoveryRails drops twin rows in For you and titles already in Trending`() {
        // Revyl 3395 (f6): the newest feed files one film under several
        // row ids ("Bodycam" 2026 twice, "Mcoca" 3x, "Speed Demon" 4x),
        // so "For you" showed the same poster twice in a row — and a
        // title can sit in both sections. Trending wins its slots
        // first; "For you" drops anything Trending already shows.
        val trending = listOf(
            post(1, "Dune", year = 2024),
            post(2, "Inception", year = 2010),
        )
        val recommended = listOf(
            post(3, "Bodycam", year = 2026),
            post(4, "Bodycam", year = 2026),
            post(5, "Inception", year = 2010),
            post(6, "Oppenheimer", year = 2023),
        )

        val (keptTrending, keptRecommended) = dedupeDiscoveryRails(trending, recommended)

        assertEquals(listOf(1, 2), keptTrending.map { it.id })
        assertEquals(listOf(3, 6), keptRecommended.map { it.id })
    }

    @Test
    fun `dedupeDiscoveryRails drops twins filed under different workRefs`() {
        // Revyl 3407 (11 Dec 2026): the live twins carry DIFFERENT work
        // refs ("Bodycam" 2026 twice), so the work-ref key never matched
        // and "For you" showed the same poster twice in a row. The
        // title + year key is the second lock: same title + year
        // collapses whatever the refs say.
        val trending = listOf(post(1, "Dune", year = 2024))
        val recommended = listOf(
            post(2, "Bodycam", year = 2026, workRef = "ref-aa11"),
            post(3, "Bodycam", year = 2026, workRef = "ref-bb22"),
            post(4, "Oppenheimer", year = 2023, workRef = "ref-cc33"),
        )

        val (keptTrending, keptRecommended) = dedupeDiscoveryRails(trending, recommended)

        assertEquals(listOf(1), keptTrending.map { it.id })
        assertEquals(listOf(2, 4), keptRecommended.map { it.id })
    }

    @Test
    fun `dedupeDiscoveryRails drops a For you title already in Trending under another workRef`() {
        // Same twin-blindness across rails: Trending's Bodycam and "For
        // you"'s Bodycam are one film under two refs — "For you" must
        // drop its copy, not show the poster twice on one screen.
        val trending = listOf(
            post(1, "Bodycam", year = 2026, workRef = "ref-aa11"),
            post(2, "Dune", year = 2024),
        )
        val recommended = listOf(
            post(3, "Bodycam", year = 2026, workRef = "ref-bb22"),
            post(4, "Oppenheimer", year = 2023),
        )

        val (keptTrending, keptRecommended) = dedupeDiscoveryRails(trending, recommended)

        assertEquals(listOf(1, 2), keptTrending.map { it.id })
        assertEquals(listOf(4), keptRecommended.map { it.id })
    }

    @Test
    fun `visibleRecommended reads the deduped For you list`() {
        val state = SearchUiState(
            trending = listOf(post(1, "Dune", year = 2024)),
            recommended = listOf(
                post(2, "Bodycam", year = 2026),
                post(3, "Bodycam", year = 2026),
            ),
        )

        assertEquals(listOf(2), state.visibleRecommended.map { it.id })
        assertEquals(listOf(1), state.visibleTrending.map { it.id })
    }
}
