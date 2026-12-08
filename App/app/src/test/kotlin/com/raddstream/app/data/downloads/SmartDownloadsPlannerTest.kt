package com.raddstream.app.data.downloads

import com.raddstream.app.network.models.CoverageType
import com.raddstream.app.network.models.LinkState
import com.raddstream.app.network.models.Playability
import com.raddstream.app.network.models.ReleaseLabelParsing
import com.raddstream.app.viewmodel.EpisodeGroup
import com.raddstream.app.viewmodel.RankedLink
import com.raddstream.app.viewmodel.RankedPrint
import com.raddstream.app.viewmodel.SeasonGroup
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Smart Downloads, plan E2: the planner picks the first unwatched,
 * unkept, keepable episode — and nothing else. These tests pin the
 * rule without a repository, a network, or a disk.
 */
class SmartDownloadsPlannerTest {

    private fun link(handle: String) = RankedLink(
        streamId = handle,
        linkId = null,
        health = LinkState.ACTIVE,
        ephemeral = false,
        resumable = true,
        playUrl = "http://127.0.0.1:8080/api/v1/stream?id=$handle",
        label = "Standard",
        kind = "direct",
        playability = Playability.BOTH,
        score = 100,
    )

    private fun print(
        releaseId: Int,
        quality: String?,
        sizeBytes: Long? = null,
        handle: String? = "h-$releaseId",
        coverage: CoverageType = CoverageType.SINGLE_EPISODE,
    ) = RankedPrint(
        releaseId = releaseId,
        rawTitle = "$quality copy",
        descriptor = ReleaseLabelParsing.describe(releaseTitle = "A Show", quality = quality),
        languages = emptyList(),
        sizeBytes = sizeBytes,
        coverage = coverage,
        season = null,
        episodeFrom = null,
        episodeTo = null,
        links = if (handle == null) emptyList() else listOf(link(handle)),
    )

    private fun episode(season: Int, number: Int, prints: List<RankedPrint>) = EpisodeGroup(
        season = season,
        numberWithinSeason = number,
        absoluteNumber = number,
        title = "Episode $number",
        prints = prints,
    )

    private fun season(number: Int, episodes: List<EpisodeGroup>) = SeasonGroup(
        number = number,
        episodes = episodes,
        packedPrints = emptyList(),
    )

    @Test
    fun picksFirstUnwatchedEpisode() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(
                    episode(1, 1, listOf(print(11, "720p"))),
                    episode(1, 2, listOf(print(21, "720p"))),
                )),
            ),
            watched = emptySet(),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertEquals("h-11", next?.handle)
        assertEquals(1, next?.episode)
        // The print's label is the descriptor's quality label, not the
        // raw quality string: a "720p" print reads "HD" everywhere the
        // viewer sees it (QUALITY_LABELS), including the Downloads row.
        assertEquals("HD", next?.printLabel)
    }

    @Test
    fun skipsWatchedEpisodes() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(
                    episode(1, 1, listOf(print(11, "720p"))),
                    episode(1, 2, listOf(print(21, "720p"))),
                    episode(1, 3, listOf(print(31, "720p"))),
                )),
            ),
            watched = setOf(1 to 1, 1 to 2),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertEquals("h-31", next?.handle)
        assertEquals(3, next?.episode)
    }

    @Test
    fun skipsAlreadyKeptEpisodes() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(
                    episode(1, 1, listOf(print(11, "720p"))),
                    episode(1, 2, listOf(print(21, "720p"))),
                )),
            ),
            watched = emptySet(),
            keptHandles = setOf("h-11"),
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertEquals("h-21", next?.handle)
    }

    @Test
    fun skipsPackedOnlyEpisodes() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(
                    episode(1, 1, listOf(print(11, "720p", coverage = CoverageType.SEASON_PACK))),
                    episode(1, 2, listOf(print(21, "720p"))),
                )),
            ),
            watched = emptySet(),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertEquals("h-21", next?.handle)
    }

    @Test
    fun vipLockedBestPrintIsSkippedNeverDownloaded() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(
                    episode(1, 1, listOf(print(11, "1080p"))),
                    episode(1, 2, listOf(print(21, "720p"))),
                )),
            ),
            watched = emptySet(),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertEquals("h-21", next?.handle)
    }

    @Test
    fun vipViewerGetsThePremiumEpisodeToo() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(episode(1, 1, listOf(print(11, "1080p"))))),
            ),
            watched = emptySet(),
            keptHandles = emptySet(),
            premiumAccess = true,
            freeQualityCap = "720p",
        )
        assertEquals("h-11", next?.handle)
    }

    @Test
    fun afterCursorPicksTheNextEpisodeAfterTheFinishedOne() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(
                    episode(1, 1, listOf(print(11, "720p"))),
                    episode(1, 2, listOf(print(21, "720p"))),
                )),
            ),
            watched = emptySet(),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
            after = 1 to 1,
        )
        assertEquals("h-21", next?.handle)
    }

    @Test
    fun afterCursorAtSeasonEndCrossesIntoTheNextSeason() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(episode(1, 1, listOf(print(11, "720p"))))),
                season(2, listOf(episode(2, 1, listOf(print(21, "720p"))))),
            ),
            watched = emptySet(),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
            after = 1 to 1,
        )
        assertEquals("h-21", next?.handle)
        assertEquals(2, next?.season)
    }

    @Test
    fun returnsNullWhenEveryEpisodeIsWatched() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(
                    episode(1, 1, listOf(print(11, "720p"))),
                    episode(1, 2, listOf(print(21, "720p"))),
                )),
            ),
            watched = setOf(1 to 1, 1 to 2),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertNull(next)
    }

    @Test
    fun episodeWithNoLinkIsSkippedSilently() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(
                    episode(1, 1, listOf(print(11, "720p", handle = null))),
                    episode(1, 2, listOf(print(21, "720p"))),
                )),
            ),
            watched = emptySet(),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertEquals("h-21", next?.handle)
    }

    @Test
    fun returnsNullWhenNothingIsKeepable() {
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(
                season(1, listOf(episode(1, 1, listOf(print(11, "720p", handle = null))))),
            ),
            watched = emptySet(),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertNull(next)
    }

    // REA #5 — Downloads For You: the storage budget, in whole gigabytes.
    // A gigabyte is a billion bytes here, the storage-GB the Settings
    // options name; a candidate whose size the server never stated counts
    // as zero, never as a guess.

    @Test
    fun `the budget admits an episode that fits`() {
        assertTrue(downloadsForYouFits(usedBytes = 1_500_000_000L, candidateSizeBytes = 400_000_000L, capGb = 2))
        assertTrue(downloadsForYouFits(usedBytes = 0L, candidateSizeBytes = null, capGb = 1))
    }

    @Test
    fun `exactly at the cap still fits`() {
        assertTrue(downloadsForYouFits(usedBytes = 1_500_000_000L, candidateSizeBytes = 500_000_000L, capGb = 2))
    }

    @Test
    fun `one byte over the cap does not fit`() {
        assertFalse(downloadsForYouFits(usedBytes = 1_500_000_000L, candidateSizeBytes = 500_000_001L, capGb = 2))
        assertFalse(downloadsForYouFits(usedBytes = 2_000_000_001L, candidateSizeBytes = null, capGb = 2))
    }

    // Screenshot pass 3 (30 Nov 2026) — Downloads identity: the row
    // title is "Series — Episode", never the episode title alone.

    private fun candidate(title: String, episode: Int = 3) = SmartDownloadCandidate(
        handle = "h-1",
        printLabel = "720p",
        title = title,
        sizeBytes = null,
        season = 1,
        episode = episode,
    )

    @Test
    fun `smart download title leads with the series name`() {
        assertEquals(
            "One Piece — The First Voyage",
            smartDownloadTitle("One Piece", candidate("The First Voyage")),
        )
    }

    @Test
    fun `smart download title falls back to Episode N when the episode has no title`() {
        assertEquals(
            "One Piece — Episode 3",
            smartDownloadTitle("One Piece", candidate("Episode 3")),
        )
    }

    @Test
    fun `smart download title falls back to Episode N when the episode title is blank`() {
        // A blank episode title filed as "" became the literal "Video",
        // which the row paints as "Untitled download" — it reads as
        // "Episode N" now, under the series name.
        assertEquals(
            "One Piece — Episode 3",
            smartDownloadTitle("One Piece", candidate("")),
        )
    }

    @Test
    fun `smart download title without a series name is the episode title alone`() {
        assertEquals("The First Voyage", smartDownloadTitle(null, candidate("The First Voyage")))
        assertEquals("The First Voyage", smartDownloadTitle("   ", candidate("The First Voyage")))
        assertEquals("Episode 3", smartDownloadTitle(null, candidate("")))
    }

    @Test
    fun `an unstated size never refuses on its own`() {
        // The budget counts what it can see: an episode the server never
        // sized is admitted, and only the bytes already on the device can
        // push the pass over the cap.
        assertTrue(downloadsForYouFits(usedBytes = 1_999_999_999L, candidateSizeBytes = null, capGb = 2))
        assertFalse(downloadsForYouFits(usedBytes = 2_000_000_000L, candidateSizeBytes = 1L, capGb = 2))
    }

    // Defect C (8 Dec 2026): a Smart Downloads candidate carries the
    // rung's other copies and its band, so it fails over and switches
    // to a resumable copy like a single download does.

    @Test
    fun candidateCarriesTheRungsBackupsAndBand() {
        val multi = RankedPrint(
            releaseId = 11,
            rawTitle = "720p copy",
            descriptor = ReleaseLabelParsing.describe(releaseTitle = "A Show", quality = "720p"),
            languages = emptyList(),
            sizeBytes = 500_000_000L,
            coverage = CoverageType.SINGLE_EPISODE,
            season = null,
            episodeFrom = null,
            episodeTo = null,
            links = listOf(link("h-11"), link("h-11b"), link("h-11c")),
        )
        val next = SmartDownloadsPlanner.nextEpisode(
            seasons = listOf(season(1, listOf(episode(1, 1, listOf(multi))))),
            watched = emptySet(),
            keptHandles = emptySet(),
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertEquals("h-11", next?.handle)
        assertEquals(listOf("h-11b", "h-11c"), next?.backupHandles)
        assertEquals("720p", next?.band)
    }
}
