package com.raddstream.app.viewmodel

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * BR-1 + BR-3 (Dec 2026): the Browse title and the effective sort.
 * Pure, so they are pinned here without a ViewModel.
 */
class BrowseTitleTest {

    @Test
    fun `the trending untyped list reads Most available, not Most copies`() {
        assertEquals("Most available", browseTitleFor(type = null, sort = "trending"))
    }

    @Test
    fun `a typed trending list keeps its type title`() {
        assertEquals("Movies", browseTitleFor(type = "movie", sort = "trending"))
        assertEquals("Series", browseTitleFor(type = "series", sort = "trending"))
        assertEquals("Anime", browseTitleFor(type = "anime", sort = "trending"))
    }

    @Test
    fun `an untyped newest list reads Recently added`() {
        assertEquals("Recently added", browseTitleFor(type = null, sort = "newest"))
        assertEquals("Recently added", browseTitleFor(type = null, sort = null))
    }

    @Test
    fun `an unknown type falls back to Catalog`() {
        assertEquals("Catalog", browseTitleFor(type = "kpop", sort = "trending"))
    }

    @Test
    fun `a route with no sort runs as trending`() {
        assertEquals("trending", effectiveBrowseSort(null))
        assertEquals("trending", effectiveBrowseSort(""))
    }

    @Test
    fun `a route sort passes through unchanged`() {
        assertEquals("newest", effectiveBrowseSort("newest"))
        assertEquals("rating", effectiveBrowseSort("rating"))
    }
}
