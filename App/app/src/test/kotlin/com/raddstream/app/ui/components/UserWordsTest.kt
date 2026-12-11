package com.raddstream.app.ui.components

import com.raddstream.app.network.models.Post
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * App-design audit (2026-11-12): "★ 100.0" on a 0–10 scale, a literal
 * "/PLOT" line on the detail screen, and the same titles repeated across
 * Home rails. Each rule in [UserWords] is pinned here so the bad input
 * can never render again.
 */
class UserWordsTest {

    @Test
    fun ratingKeepsAValidTenScaleValue() {
        assertEquals("8.6", UserWords.displayRating("8.6"))
        assertEquals("10.0", UserWords.displayRating("10"))
    }

    @Test
    fun ratingDividesAHundredScaleValueByTen() {
        // The audit's "★ 100.0": a 0–100 value on a 0–10 badge.
        assertEquals("10.0", UserWords.displayRating("100.0"))
        assertEquals("7.6", UserWords.displayRating("76"))
    }

    @Test
    fun ratingHidesUnparseableOrOutOfRangeValues() {
        assertNull(UserWords.displayRating(null))
        assertNull(UserWords.displayRating(""))
        assertNull(UserWords.displayRating("abc"))
        assertNull(UserWords.displayRating("-1"))
        assertNull(UserWords.displayRating("101"))
        assertNull(UserWords.displayRating("Unknown"))
    }

    @Test
    fun ratingZeroMeansNoRatingRecorded() {
        // Dev-cleanup (Nov 2026): a 0.0 is "no rating recorded", not "rated
        // zero" — it painted "★ 0.0" on tiles and "0.0 IMDb" on Detail.
        assertNull(UserWords.displayRating("0"))
        assertNull(UserWords.displayRating("0.0"))
        assertNull(UserWords.displayRating("0.00"))
    }

    @Test
    fun synopsisDropsSectionMarkerLines() {
        val text = "A thief steals a dream.\n/PLOT\nHe wakes up changed."
        assertEquals(
            "A thief steals a dream.\nHe wakes up changed.",
            UserWords.stripSectionMarkers(text),
        )
    }

    @Test
    fun cleanSynopsisStripsTheDownloadSitePrefix() {
        // Frame-audit T4: The Penguin's scraped description opens with
        // site SEO, then the real synopsis — only the real part survives.
        val text = "The Penguin Watch Online Full Season Desi Cinemas Tv playdesi " +
            "download in HD Print Free Desicinema Movies. With the city in peril " +
            "following the seawall's collapse, Oswald Cobb seeks to fill the power vacuum left behind."
        assertEquals(
            "With the city in peril following the seawall's collapse, Oswald Cobb " +
                "seeks to fill the power vacuum left behind.",
            UserWords.cleanSynopsis(text),
        )
    }

    @Test
    fun cleanSynopsisHidesAnAllSpamDescription() {
        // Frame-audit T4: My Penguin Friend's description is spam in
        // every sentence — no clean synopsis survives, so the screen
        // hides the description instead of showing the spam.
        val text = "Watch & download My Penguin Friend (2024) Hindi Dubbed on in " +
            "100MB, 300MB, 480p, 720p & 1080p HEVC. Dual audio, ESubs"
        assertNull(UserWords.cleanSynopsis(text))
    }

    @Test
    fun cleanSynopsisKeepsARealSynopsisWhole() {
        val text = "With the city in peril following the seawall's collapse, " +
            "Oswald Cobb seeks to fill the power vacuum left behind."
        assertEquals(text, UserWords.cleanSynopsis(text))
    }

    @Test
    fun cleanSynopsisRemovesLiteralEscapedNewlines() {
        // Screenshot pass 3 (30 Nov 2026): post 61197 (One Piece: East
        // Blue) carries the four characters `\r\n` in its synopsis, and
        // the Detail screen painted them literally — "...Pirates.\r\n\r\n
        // Monk...". The escape sequences are paragraph breaks in the
        // source, not content: they read as spaces.
        val text = "Years ago, the fearsome Pirate King, Gol D. Roger was executed." +
            "\\r\\n\\r\\nMonk D. Luffy sets sail."
        assertEquals(
            "Years ago, the fearsome Pirate King, Gol D. Roger was executed. " +
                "Monk D. Luffy sets sail.",
            UserWords.cleanSynopsis(text),
        )
    }

    @Test
    fun cleanSynopsisRemovesRealCarriageReturns() {
        // Screenshot pass 3 (30 Nov 2026): 324 catalog synopses carry a
        // real CR/LF — the same paragraph break, stored as bytes instead
        // of escapes. It reads as a space too.
        val text = "First sentence.\r\n\r\nSecond sentence."
        assertEquals("First sentence. Second sentence.", UserWords.cleanSynopsis(text))
    }

    @Test
    fun synopsisDropsAMarkerGluedByLiteralEscapes() {
        // Screenshot pass 3 (30 Nov 2026): a "/PLOT" marker glued to the
        // synopsis by literal `\r\n` escapes is one line with the text,
        // so the line filter cannot see it until the escapes become real
        // line breaks.
        val text = "A thief steals a dream.\\r\\n/PLOT\\r\\nHe wakes up changed."
        assertEquals(
            "A thief steals a dream.\nHe wakes up changed.",
            UserWords.stripSectionMarkers(text),
        )
    }

    @Test
    fun sharedPosterUrlsFlagsOnePosterOnTwoWorks() {
        // Frame-audit T5: the MASTERPLAN poster sat on unrelated titles.
        val posts = listOf(
            Post(id = 1, title = "My Penguin Friend", posterUrl = "https://img/p.jpg"),
            Post(id = 2, title = "Toy Story 5", posterUrl = "https://img/p.jpg"),
            Post(id = 3, title = "Doraemon", posterUrl = "https://img/d.jpg"),
        )
        assertEquals(
            mapOf("https://img/p.jpg" to listOf("My Penguin Friend", "Toy Story 5")),
            UserWords.sharedPosterUrls(posts),
        )
    }

    @Test
    fun sharedPosterUrlsIgnoresTheSameWorkTwice() {
        // One work filed twice is the rails' dedupe job, not a re-attach.
        val posts = listOf(
            Post(id = 1, title = "My Penguin Friend", posterUrl = "https://img/p.jpg"),
            Post(id = 4, title = "My Penguin Friend", posterUrl = "https://img/p.jpg"),
        )
        assertTrue(UserWords.sharedPosterUrls(posts).isEmpty())
    }

    @Test
    fun synopsisKeepsSlashesInsideSentences() {
        val text = "A comedy/drama about two friends."
        assertEquals(text, UserWords.stripSectionMarkers(text))
    }

    @Test
    fun dataEstimateNamesTheSameCostsAsThePlayerSheet() {
        assertEquals("≈ 700 MB/hour", UserWords.dataEstimateForQuality("480p"))
        assertEquals("≈ 1.5 GB/hour", UserWords.dataEstimateForQuality("720p"))
        assertEquals("≈ 3 GB/hour", UserWords.dataEstimateForQuality("1080p"))
        assertNull(UserWords.dataEstimateForQuality("cam"))
    }

    @Test
    fun titleBreaksBeforeAtSignNeverInsideTheNumber() {
        // "Kesariya@100" wrapped as "Kesariya@1 / 00" in the audit.
        val broken = UserWords.breakableTitle("Kesariya@100")
        assertEquals("Kesariya\u200B@100", broken)
        // The number itself carries no break opportunity.
        assert(!broken.substringAfter("@").contains("\u200B"))
    }

    @Test
    fun workKeyPrefersTheWorkRef() {
        assertEquals("work:salaar-2023", UserWords.workKey("Salaar-2023", "Salaar", 2023))
        assertEquals(
            "title:salaar part 1 ceasefire:2023",
            UserWords.workKey(null, "Salaar: Part 1 – Ceasefire", 2023),
        )
        assertEquals(
            "title:salaar part 1 2023 multi audios:2023",
            UserWords.workKey("  ", "Salaar - Part 1 (2023) Multi Audios", 2023),
        )
    }

    @Test
    fun railDedupeKeepsFirstRailAndDropsRepeats() {
        val (first, seen) = UserWords.dedupeAcrossRails(
            listOf("a", "b", "c"), emptySet(), { it },
        )
        assertEquals(listOf("a", "b", "c"), first)
        val (second, _) = UserWords.dedupeAcrossRails(
            listOf("b", "c", "d"), seen, { it },
        )
        assertEquals(listOf("d"), second)
    }

    // Video audit issue 39 (Nov 2026): of two rows for one work, the
    // metadata-complete row wins the slot — a tile never reads a bare
    // row while its twin carries a poster and a rating (the rating
    // lives on Detail now; the card itself paints poster + title +
    // language).
    private fun dedupePost(id: Int, posterUrl: String?, rating: String?) = Post(
        id = id,
        title = "Salaar",
        cleanTitle = "Salaar",
        year = 2023,
        posterUrl = posterUrl,
        imdbRating = rating,
    )

    @Test
    fun railDedupePrefersTheMetadataCompleteRow() {
        val bare = dedupePost(1, null, null)
        val complete = dedupePost(2, "https://example.test/poster.jpg", "8.6")
        val (kept, _) = UserWords.dedupeAcrossRails(
            listOf(bare, complete), emptySet(),
            keyOf = { "title:salaar:2023" },
            prefer = UserWords::preferCompletePost,
        )
        assertEquals(listOf(complete), kept)
    }

    @Test
    fun railDedupeKeepsTheFirstRowOnATie() {
        val complete = dedupePost(1, "https://example.test/poster.jpg", "8.6")
        val twin = dedupePost(2, "https://example.test/other.jpg", "8.6")
        val (kept, _) = UserWords.dedupeAcrossRails(
            listOf(complete, twin), emptySet(),
            keyOf = { "title:salaar:2023" },
            prefer = UserWords::preferCompletePost,
        )
        assertEquals(listOf(complete), kept)
    }

    @Test
    fun railDedupePrefersAPosterOverARatingAlone() {
        // Poster-only (score 1) beats rating-only (score 1)? No — a tie
        // keeps the first row. Only a strictly better row wins the slot.
        val ratedOnly = dedupePost(1, null, "8.6")
        val posterOnly = dedupePost(2, "https://example.test/poster.jpg", null)
        val (kept, _) = UserWords.dedupeAcrossRails(
            listOf(ratedOnly, posterOnly), emptySet(),
            keyOf = { "title:salaar:2023" },
            prefer = UserWords::preferCompletePost,
        )
        assertEquals(listOf(ratedOnly), kept)
    }

    @Test
    fun railDedupePreferenceNeverCrossesRails() {
        // A key already seen on an earlier rail drops outright, even when
        // the later row is the complete one — first rail wins the work.
        val bare = dedupePost(1, null, null)
        val (_, seen) = UserWords.dedupeAcrossRails(
            listOf(bare), emptySet(),
            keyOf = { "title:salaar:2023" },
            prefer = UserWords::preferCompletePost,
        )
        val complete = dedupePost(2, "https://example.test/poster.jpg", "8.6")
        val (kept, _) = UserWords.dedupeAcrossRails(
            listOf(complete), seen,
            keyOf = { "title:salaar:2023" },
            prefer = UserWords::preferCompletePost,
        )
        assertEquals(emptyList<Post>(), kept)
    }

    @Test
    fun railDedupeSecondKeyCollapsesTwinsWithDifferentWorkRefs() {
        // Revyl 3407 (11 Dec 2026): one film filed under two different
        // work refs never matched on the ref key alone. The title + year
        // second key collapses them — the first row keeps the slot.
        val first = dedupePost(1, "https://example.test/poster.jpg", "8.6")
            .copy(workRef = "ref-aa11")
        val twin = dedupePost(2, "https://example.test/other.jpg", "8.6")
            .copy(workRef = "ref-bb22")
        val (kept, _) = UserWords.dedupeAcrossRails(
            listOf(first, twin), emptySet(),
            keyOf = { UserWords.workKey(it.workRef, it.displayTitle, it.year) },
            prefer = UserWords::preferCompletePost,
            keyOf2 = { UserWords.titleYearKey(it.displayTitle, it.year) },
        )
        assertEquals(listOf(first), kept)
    }

    @Test
    fun railDedupeSecondKeyPrefersTheCompleteTwinInTheSameRail() {
        // The prefer swap answers on either key: a bare first row loses
        // its slot to the complete twin even when the refs differ.
        val bare = dedupePost(1, null, null).copy(workRef = "ref-aa11")
        val complete = dedupePost(2, "https://example.test/poster.jpg", "8.6")
            .copy(workRef = "ref-bb22")
        val (kept, _) = UserWords.dedupeAcrossRails(
            listOf(bare, complete), emptySet(),
            keyOf = { UserWords.workKey(it.workRef, it.displayTitle, it.year) },
            prefer = UserWords::preferCompletePost,
            keyOf2 = { UserWords.titleYearKey(it.displayTitle, it.year) },
        )
        assertEquals(listOf(complete), kept)
    }

    @Test
    fun railDedupeSecondKeyDropsCrossRailTwinsWithDifferentWorkRefs() {
        // A title + year already seen on an earlier rail drops outright
        // — even the complete row — first rail wins the work, whatever
        // the refs say.
        val first = dedupePost(1, null, null).copy(workRef = "ref-aa11")
        val (_, seen) = UserWords.dedupeAcrossRails(
            listOf(first), emptySet(),
            keyOf = { UserWords.workKey(it.workRef, it.displayTitle, it.year) },
            prefer = UserWords::preferCompletePost,
            keyOf2 = { UserWords.titleYearKey(it.displayTitle, it.year) },
        )
        val complete = dedupePost(2, "https://example.test/poster.jpg", "8.6")
            .copy(workRef = "ref-bb22")
        val (kept, _) = UserWords.dedupeAcrossRails(
            listOf(complete), seen,
            keyOf = { UserWords.workKey(it.workRef, it.displayTitle, it.year) },
            prefer = UserWords::preferCompletePost,
            keyOf2 = { UserWords.titleYearKey(it.displayTitle, it.year) },
        )
        assertEquals(emptyList<Post>(), kept)
    }

    @Test
    fun trimToWordBoundaryBacksOffAMidWordCut() {
        // "Strange New W…" — the layout cut inside "World".
        assertEquals(
            "Strange New…",
            UserWords.trimToWordBoundary("Strange New World", 13),
        )
        assertEquals(
            "Accident Man: Hitman's…",
            UserWords.trimToWordBoundary("Accident Man: Hitman's Holiday", 24),
        )
    }

    @Test
    fun trimToWordBoundaryTreatsNonBreakingSpaceAsABoundary() {
        // Screenshot pass 3 (30 Nov 2026): scraped titles carry U+00A0
        // separators, and Character.isWhitespace does not count U+00A0 —
        // so a title whose only separator is one read as having no
        // boundary at all, and the trim returned the mid-word cut
        // unchanged ("My Studio / FamilyStro…").
        assertEquals(
            "My\u00A0Studio\u2026",
            UserWords.trimToWordBoundary("My\u00A0Studio\u00A0FamilyStory", 14),
        )
        // A lone NBSP separator, long first word: the old space-only
        // search found no boundary and returned the text unchanged.
        assertEquals(
            "FamilyStory\u2026",
            UserWords.trimToWordBoundary("FamilyStory\u00A0Chronicles", 15),
        )
    }

    @Test
    fun trimToWordBoundaryLeavesABoundaryCutAlone() {
        assertEquals("Strange New World", UserWords.trimToWordBoundary("Strange New World", 11))
        assertEquals("Strange New World", UserWords.trimToWordBoundary("Strange New World", 12))
        assertEquals("Strange New World", UserWords.trimToWordBoundary("Strange New World", 17))
        assertEquals("Strange New World", UserWords.trimToWordBoundary("Strange New World", 0))
    }

    @Test
    fun trimToWordBoundaryNeverLeavesABareStub() {
        // Video audit #11: the Pick 3 card's first title rendered as a
        // bare "The…" — the layout cut inside "Iceblade" and the trim
        // backed off past the only word that fit. A lone short word is a
        // stub, not a fragment: the layout's own mid-word cut stays, and
        // shows strictly more of the title.
        val title = "The Iceblade Sorcerer Shall Rule the World"
        assertEquals(title, UserWords.trimToWordBoundary(title, 8))
        assertEquals("A Beautiful Mind", UserWords.trimToWordBoundary("A Beautiful Mind", 5))
        assertEquals("It Follows", UserWords.trimToWordBoundary("It Follows", 5))
    }

    @Test
    fun trimToWordBoundaryStillTrimsARealFragment() {
        // The M2 rule survives the stub guard: two or more words, or one
        // long word, still trim to a clean boundary.
        assertEquals(
            "Strange New…",
            UserWords.trimToWordBoundary("Strange New World", 13),
        )
        assertEquals(
            "Stranger…",
            UserWords.trimToWordBoundary("Stranger Things", 10),
        )
        assertEquals(
            "My Fair…",
            UserWords.trimToWordBoundary("My Fair Lady", 10),
        )
    }

    @Test
    fun detailTitleStripsYearLanguageAndTypeSuffix() {
        // The live post 21013 shape: the clean title carries all three
        // suffixes the meta line already states.
        assertEquals(
            "No Hard Feelings",
            UserWords.detailTitle(
                displayTitle = null,
                cleanTitle = "No Hard Feelings (2023) English Movie",
                title = "No Hard Feelings 2023 AMZN Dual Audio Hindi (ORG 5.1) 1080p 720p 480p WEB-DL x264 ESubs",
                year = 2023,
                contentType = "movie",
                languages = listOf("English"),
            ),
        )
    }

    @Test
    fun detailTitlePrefersTheServerDisplayTitle() {
        // Live post 225039: the server's display title is already clean,
        // so it wins over the suffixed clean title — and the mid-title
        // "(2023)" inside it survives the strip, which only touches the tail.
        assertEquals(
            "No Hard Feelings v2 – HDCAMRip",
            UserWords.detailTitle(
                displayTitle = "No Hard Feelings v2 – HDCAMRip",
                cleanTitle = "No Hard Feelings (2023) v2 – HDCAMRip [HINDI HQ DUBBED] Full Movie",
                title = "No Hard Feelings (2023) v2 – HDCAMRip [HINDI HQ DUBBED] Full Movie",
                year = 2023,
                contentType = "movie",
                languages = listOf("Hindi"),
            ),
        )
    }

    @Test
    fun detailTitleFallsBackToTheRawTitle() {
        assertEquals(
            "Raw",
            UserWords.detailTitle(
                displayTitle = null,
                cleanTitle = null,
                title = "Raw (2023) Movie",
                year = 2023,
                contentType = "movie",
                languages = emptyList(),
            ),
        )
    }

    @Test
    fun stripTitleSuffixesKeepsWordsThatAreNotSuffixes() {
        // Only the tail is ever touched.
        assertEquals("The English Patient", UserWords.stripTitleSuffixes("The English Patient", 1996, "movie", listOf("English")))
        assertEquals("1917", UserWords.stripTitleSuffixes("1917", 2019, "movie", emptyList()))
        assertEquals(
            "No Hard Feelings (2023) v2 – HDCAMRip",
            UserWords.stripTitleSuffixes("No Hard Feelings (2023) v2 – HDCAMRip", 2023, "movie", listOf("Hindi")),
        )
    }

    @Test
    fun stripTitleSuffixesNeedsThePostsOwnLanguageAndYear() {
        // A trailing language word the post never listed is part of the
        // title, not a suffix.
        assertEquals("Salaar Hindi", UserWords.stripTitleSuffixes("Salaar Hindi", 2023, "movie", listOf("Telugu")))
        // A year that is not the post's year stays.
        assertEquals("Jawan (2022)", UserWords.stripTitleSuffixes("Jawan (2022)", 2023, "movie", emptyList()))
        // …unless the post carries no year at all, when any year goes.
        assertEquals("Jawan", UserWords.stripTitleSuffixes("Jawan (2023)", null, "movie", emptyList()))
    }

    @Test
    fun stripTitleSuffixesStripsTheSeriesTypeWord() {
        assertEquals("Breaking Bad", UserWords.stripTitleSuffixes("Breaking Bad TV Series", null, "series", emptyList()))
        assertEquals("Dark", UserWords.stripTitleSuffixes("Dark Series", null, "tv_series", emptyList()))
    }

    @Test
    fun stripTitleSuffixesStripsSeasonSuffixes() {
        // Home review (Nov 2026): the hero and Detail title must never
        // carry the season the meta line already states.
        assertEquals("It's Showtime", UserWords.stripTitleSuffixes("It's Showtime (2026) S1-S2", 2026, "series", emptyList()))
        assertEquals("Show", UserWords.stripTitleSuffixes("Show S01–S03", null, "series", emptyList()))
        assertEquals("Show", UserWords.stripTitleSuffixes("Show S1", null, "series", emptyList()))
        assertEquals("Show", UserWords.stripTitleSuffixes("Show Season 2", null, "series", emptyList()))
        // A title that IS a season token keeps it — the strip never
        // empties the title.
        assertEquals("S1", UserWords.stripTitleSuffixes("S1", null, "series", emptyList()))
    }

    @Test
    fun stripTitleSuffixesStripsEpisodeRangeSuffixes() {
        // Screenshot pass 2, issue 8 (30 Nov 2026): the "(EP 5-20)"
        // slice the catalog filed the work under must not ride the
        // header title — the episode section already states it, and
        // the rail's "(EP 5-20)" read against "Season 1 — 26 episodes".
        assertEquals("Show", UserWords.stripTitleSuffixes("Show (EP 5-20)", null, "series", emptyList()))
        assertEquals("Show", UserWords.stripTitleSuffixes("Show (EP5-20)", null, "series", emptyList()))
        assertEquals("Show", UserWords.stripTitleSuffixes("Show (Episode 5-20)", null, "series", emptyList()))
        assertEquals("Show", UserWords.stripTitleSuffixes("Show (2023) (EP 5-20)", 2023, "series", emptyList()))
        // A single episode is not a range — it stays.
        assertEquals("Show (EP 5)", UserWords.stripTitleSuffixes("Show (EP 5)", null, "series", emptyList()))
        // A title that IS the marker keeps it.
        assertEquals("(EP 5-20)", UserWords.stripTitleSuffixes("(EP 5-20)", null, "series", emptyList()))
    }
}
