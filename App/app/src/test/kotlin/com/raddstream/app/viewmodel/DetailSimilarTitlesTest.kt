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
    fun `filterSimilarTitles drops candidates whose poster was already kept`() {
        // Revyl 3395 (f8): the server files one TMDB poster path on
        // several unrelated works — Inception, The Marvels, Captain
        // Marvel, Monster Island and America Is Sinking all carry
        // .../t/p/original/7ULXMNvmZSi13zN3EZjz8wbER9B.jpg — so a
        // rail of different titles painted the same poster 3x. One
        // card per poster image: the first keeper wins the slot.
        val current = PostDetail(
            id = 42,
            title = "Inception (2010)",
            cleanTitle = "Inception",
            year = 2010,
            workRef = "work:inception:2010",
        )
        val sharedPoster = "https://image.tmdb.org/t/p/original/7ULXMNvmZSi13zN3EZjz8wbER9B.jpg"
        val candidates = listOf(
            Post(id = 100, title = "The Marvels", cleanTitle = "The Marvels", year = 2023, posterUrl = sharedPoster),
            Post(id = 101, title = "Captain Marvel", cleanTitle = "Captain Marvel", year = 2019, posterUrl = sharedPoster),
            // Same image at a different TMDB size — still one poster.
            Post(id = 102, title = "Monster Island", cleanTitle = "Monster Island", year = 2019, posterUrl = "https://image.tmdb.org/t/p/w342/7ULXMNvmZSi13zN3EZjz8wbER9B.jpg"),
            Post(id = 103, title = "Moonfall", cleanTitle = "Moonfall", year = 2022, posterUrl = "https://example.test/moonfall.jpg"),
            // A missing poster is not a duplicate — both stay.
            Post(id = 104, title = "No Poster A", cleanTitle = "No Poster A", year = 2022),
            Post(id = 105, title = "No Poster B", cleanTitle = "No Poster B", year = 2022),
        )

        val filtered = filterSimilarTitles(candidates, current)

        assertEquals(listOf(100, 103, 104, 105), filtered.map { it.id })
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
}
