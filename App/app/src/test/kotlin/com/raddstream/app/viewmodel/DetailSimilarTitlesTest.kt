package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.PostDetail
import com.raddstream.app.ui.screens.detailErrorMetadataLine
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Verifies pure Detail screen/viewmodel helpers added for F18 (Similar titles
 * filtering) and Item 1 (humanized Detail error metadata line).
 */
class DetailSimilarTitlesTest {

    @Test
    fun `filterSimilarTitles excludes current title by id, workRef, or normalized title+year and deduplicates`() {
        val current = PostDetail(
            id = 42,
            title = "Jawan (2023)",
            cleanTitle = "Jawan",
            year = 2023,
            workRef = "work:jawan:2023",
        )
        val candidates = listOf(
            Post(id = 42, title = "Jawan", cleanTitle = "Jawan", year = 2023),
            Post(id = 100, title = "Jawan Dubbed", cleanTitle = "Jawan", year = 2023, workRef = "work:jawan:2023"),
            Post(id = 101, title = "Jawan!", cleanTitle = "Jawan!", year = 2023),
            Post(id = 200, title = "Pathaan", cleanTitle = "Pathaan", year = 2023, workRef = "work:pathaan"),
            Post(id = 201, title = "Pathaan Mirror", cleanTitle = "Pathaan", year = 2023, workRef = "work:pathaan"),
            Post(id = 300, title = "Dunki", cleanTitle = "Dunki", year = 2023),
        )

        val filtered = filterSimilarTitles(candidates, current)

        assertEquals(listOf(200, 300), filtered.map { it.id })
    }

    @Test
    fun `detailErrorMetadataLine formats known year, type, and drops Unknown or N_A languages`() {
        val post = Post(
            id = 10,
            title = "Sample",
            year = 2024,
            contentType = "movie",
            language = "Hindi + Unknown + English + N/A + Tamil",
        )

        assertEquals("2024 · Movie · Hindi, English", detailErrorMetadataLine(post))
    }

    @Test
    fun `detailErrorMetadataLine returns null when no metadata fields exist`() {
        val empty = Post(id = 11, title = "Bare", year = null, contentType = null, language = "Unknown")

        assertNull(detailErrorMetadataLine(empty))
    }

    // Screenshot pass 5 (1 Dec 2026): the empty-art hero borrows a
    // sibling's art — same work_ref, from rows already cached. Post
    // 159084 "ONE PIECE (2026) Season 2" carries no poster and no
    // backdrop; its siblings 2046/8522/1505 share its work_ref and do.
    @Test
    fun `siblingArtPost prefers a same-work sibling with backdrops over a poster-only sibling`() {
        val current = PostDetail(
            id = 159084, title = "ONE PIECE (2026) Season 2",
            workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g", tmdbId = 111110,
        )
        val candidates = listOf(
            Post(id = 1505, title = "One Piece (2023)", workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g",
                posterUrl = "https://iili.io/qRRLsHP.jpg"),
            Post(id = 2046, title = "One Piece (2023)", workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g",
                posterUrl = "https://image.tmdb.org/t/p/w500/dT16hxnY0FJ5rHV1cPR74vHS8wN.jpg",
                backdropUrls = "[\"https://image.tmdb.org/t/p/original/bd1.jpg\"]"),
        )

        assertEquals(2046, siblingArtPost(current, candidates)?.id)
    }

    @Test
    fun `siblingArtPost falls back to a poster-only sibling when no sibling has backdrops`() {
        val current = PostDetail(
            id = 159084, title = "ONE PIECE (2026) Season 2",
            workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g", tmdbId = 111110,
        )
        val candidates = listOf(
            Post(id = 1505, title = "One Piece (2023)", workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g",
                posterUrl = "https://iili.io/qRRLsHP.jpg"),
        )

        assertEquals(1505, siblingArtPost(current, candidates)?.id)
    }

    @Test
    fun `siblingArtPost never matches the current post itself`() {
        val current = PostDetail(
            id = 159084, title = "ONE PIECE (2026) Season 2",
            workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g", tmdbId = 111110,
        )
        val candidates = listOf(
            Post(id = 159084, title = "ONE PIECE (2026) Season 2",
                workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g",
                posterUrl = "https://iili.io/qRRLsHP.jpg"),
        )

        assertNull(siblingArtPost(current, candidates))
    }

    @Test
    fun `siblingArtPost returns null when the current workRef is blank`() {
        val current = PostDetail(id = 159084, title = "ONE PIECE (2026) Season 2", tmdbId = 111110)
        val candidates = listOf(
            Post(id = 1505, title = "One Piece (2023)", workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g",
                posterUrl = "https://iili.io/qRRLsHP.jpg"),
        )

        assertNull(siblingArtPost(current, candidates))
    }

    @Test
    fun `siblingArtPost never matches a different work with the same tmdb id`() {
        // TMDb ids collide across the movie/TV namespaces — the match is
        // on work_ref, never on tmdb_id.
        val current = PostDetail(
            id = 159084, title = "ONE PIECE (2026) Season 2",
            workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g", tmdbId = 111110,
        )
        val candidates = listOf(
            Post(id = 999001, title = "Some Other 111110", workRef = "work:some-other:111110",
                tmdbId = 111110, posterUrl = "https://example.com/other.jpg"),
        )

        assertNull(siblingArtPost(current, candidates))
    }

    @Test
    fun `siblingArtPost returns null when no sibling carries art`() {
        val current = PostDetail(
            id = 159084, title = "ONE PIECE (2026) Season 2",
            workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g", tmdbId = 111110,
        )
        val candidates = listOf(
            Post(id = 159116, title = "ONE PIECE (2026) Season 2",
                workRef = "gQAPsqIZYTeW_R8-9M1kisABmtZv6g"),
        )

        assertNull(siblingArtPost(current, candidates))
    }
}
