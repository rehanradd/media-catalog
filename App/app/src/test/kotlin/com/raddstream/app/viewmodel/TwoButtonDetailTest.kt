package com.raddstream.app.viewmodel

import com.raddstream.app.data.downloads.DeviceDownload
import com.raddstream.app.data.downloads.DeviceDownloadState
import com.raddstream.app.network.models.CoverageType
import com.raddstream.app.network.models.LadderAuto
import com.raddstream.app.network.models.LadderLink
import com.raddstream.app.network.models.LadderTier
import com.raddstream.app.network.models.LinkState
import com.raddstream.app.network.models.OptionGroup
import com.raddstream.app.network.models.Playability
import com.raddstream.app.network.models.ReleaseLabelParsing
import com.raddstream.app.network.models.VerifiedDownloadQuality
import com.raddstream.app.player.LadderForScope
import com.raddstream.app.player.QualityOption
import com.raddstream.app.player.StreamCategory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 2-button detail (Nov 2026): the pure decision layer behind the Play /
 * Download redesign — sheet rows, the recommended row, the per-episode
 * ladder (the P1 fix), the next episode to watch, and the free-space
 * gate. Pure, so every branch pins here without a ViewModel. The
 * screen only paints what these functions decide, and the ViewModel
 * only calls them — so a row this file pins cannot be re-decided
 * somewhere else on the page.
 */
class TwoButtonDetailTest {

    private fun option(
        band: String,
        title: String = band,
        streamId: String = "h-$band",
        sizeBytes: Long? = null,
        copies: Int = 1,
        playsHere: Boolean = true,
        isProviderPage: Boolean = false,
        streamCategory: StreamCategory? = null,
    ) = QualityOption(
        band = band,
        title = title,
        streamId = streamId,
        playUrl = "http://example.invalid/play/$band",
        sizeBytes = sizeBytes,
        backupHandles = emptyList(),
        playsHere = playsHere,
        resumable = true,
        copies = copies,
        isProviderPage = isProviderPage,
        streamCategory = streamCategory,
    )

    private fun ladder(autoBand: String? = "720p") = LadderForScope(
        options = listOf(
            option("1080p", "1080p Full HD", sizeBytes = 1_073_741_824L, copies = 3),
            option("720p", "720p HD"),
            option(
                "480p",
                "480p",
                sizeBytes = 800_000_000L,
                streamCategory = StreamCategory(StreamCategory.Kind.INSTANT_STREAM, "M3U8"),
            ),
        ),
        autoBand = autoBand,
        downloadOnlyBands = emptyList(),
    )

    @Test
    fun bandDisplayNameIsNumberPlusPlainWord() {
        assertEquals("4K Ultra HD", bandDisplayName("2160p"))
        assertEquals("1080p Full HD", bandDisplayName("1080p"))
        assertEquals("720p HD", bandDisplayName("720p"))
        assertEquals("480p", bandDisplayName("480p"))
        assertEquals("SD", bandDisplayName("sd"))
        assertEquals("weird", bandDisplayName("weird"))
    }

    @Test
    fun bestForLineIsPlainAndNullWhenUnknown() {
        assertEquals("Sharp on big screens", bestForLine("1080p"))
        assertEquals("Best for phones", bestForLine("720p"))
        assertEquals("Good on slow data", bestForLine("480p"))
        assertNull(bestForLine("weird"))
    }

    @Test
    fun playSheetLeadsWithAutoAsTheOnlyRecommendedRow() {
        val rows = sheetRowsFor(ladder(), QualitySheetMode.PLAY, premiumAccess = false, freeQualityCap = "720p")
        assertEquals("auto", rows.first().band)
        assertTrue(rows.first().isAuto)
        assertTrue(rows.first().isRecommended)
        // Exactly one Recommended row per sheet — and in PLAY it is the
        // Auto row, never 720p.
        assertEquals(1, rows.count { it.isRecommended })
        assertFalse(rows.first { it.band == "720p" }.isRecommended)
        // Best first after Auto: 1080p, 720p, 480p.
        assertEquals(listOf("auto", "1080p", "720p", "480p"), rows.map { it.band })
    }

    @Test
    fun playSheetShowsLockedRowsGreyedNeverHidden() {
        val rows = sheetRowsFor(ladder(), QualitySheetMode.PLAY, premiumAccess = false, freeQualityCap = "720p")
        val locked = rows.first { it.band == "1080p" }
        assertTrue(locked.isLocked)
        assertEquals("1080p Full HD", locked.title)
        // The free rows stay open.
        assertFalse(rows.first { it.band == "720p" }.isLocked)
        assertFalse(rows.first { it.band == "480p" }.isLocked)
        // A VIP viewer locks nothing.
        val vip = sheetRowsFor(ladder(), QualitySheetMode.PLAY, premiumAccess = true, freeQualityCap = "720p")
        assertFalse(vip.any { it.isLocked })
    }

    @Test
    fun playSheetShowsDataPerHourAndVersionsAsSafetyNet() {
        val rows = sheetRowsFor(ladder(), QualitySheetMode.PLAY, premiumAccess = false, freeQualityCap = "720p")
        assertEquals("≈ 3 GB/hour", rows.first { it.band == "1080p" }.dataPerHour)
        assertEquals("≈ 1.5 GB/hour", rows.first { it.band == "720p" }.dataPerHour)
        assertEquals("≈ 700 MB/hour", rows.first { it.band == "480p" }.dataPerHour)
        // DT-3 (Dec 2026): the safety-net note speaks the page's own
        // "versions" language, never the backend word "copies".
        assertEquals("· 2 more versions if this one fails", rows.first { it.band == "1080p" }.copiesNote)
        assertNull(rows.first { it.band == "720p" }.copiesNote)
        // PLAY never shows a size: the size is what a download costs,
        // not what an hour of watching costs.
        assertTrue(rows.all { it.sizeLine == null })
    }

    @Test
    fun safetyNetNoteUsesSingularVersionForOneExtra() {
        val twoCopy = LadderForScope(
            options = listOf(option("720p", "720p HD", copies = 2)),
            autoBand = "720p",
            downloadOnlyBands = emptyList(),
        )
        val rows = sheetRowsFor(twoCopy, QualitySheetMode.PLAY, premiumAccess = false, freeQualityCap = "720p")
        assertEquals("· 1 more version if this one fails", rows.first { it.band == "720p" }.copiesNote)
    }

    @Test
    fun seasonPlayLabelNamesTheEpisodeItWillPlay() {
        // SN-2 (Dec 2026): the button says WHICH episode it plays,
        // in the detail page's "S1:E3" shape, plus the quality when
        // one is named — never the bare "Play Season" while a next
        // episode is known.
        assertEquals("Play S1:E3 · 1080p", seasonPlayLabelFor(1 to 3, "1080p"))
        assertEquals("Play S2:E1", seasonPlayLabelFor(2 to 1, null))
        assertEquals("Play Season", seasonPlayLabelFor(null, "1080p"))
        assertEquals("Play Season", seasonPlayLabelFor(null, null))
    }

    @Test
    fun downloadSheetHasNoAutoRowAndRecommends720p() {
        val rows = sheetRowsFor(ladder(), QualitySheetMode.DOWNLOAD, premiumAccess = false, freeQualityCap = "720p")
        assertFalse(rows.any { it.isAuto })
        assertEquals(1, rows.count { it.isRecommended })
        assertTrue(rows.first { it.band == "720p" }.isRecommended)
        assertEquals(listOf("1080p", "720p", "480p"), rows.map { it.band })
    }

    @Test
    fun downloadSheetShowsSizeWhenKnownAndNeverInventsOne() {
        val rows = sheetRowsFor(ladder(), QualitySheetMode.DOWNLOAD, premiumAccess = false, freeQualityCap = "720p")
        assertEquals("1.0 GB", rows.first { it.band == "1080p" }.sizeLine)
        // Frame-audit D2 (29 Nov 2026): 720p's server never named a size,
        // so the row says so — "Size shows once downloading" — instead of
        // a blank where the size should be. Nothing is invented: no size
        // is guessed, the line just states when it appears.
        assertEquals("Size shows once downloading", rows.first { it.band == "720p" }.sizeLine)
        // No data/hour on a download row.
        assertTrue(rows.all { it.dataPerHour == null })
    }

    @Test
    fun downloadSheetHlsRowReadsSaveForOfflineNeverASize() {
        val rows = sheetRowsFor(ladder(), QualitySheetMode.DOWNLOAD, premiumAccess = false, freeQualityCap = "720p")
        val hls = rows.first { it.band == "480p" }
        assertTrue(hls.isHls)
        assertEquals("Save for offline", hls.downloadNote)
        // Even though the server named a size, a playlist stream never shows one.
        assertNull(hls.sizeLine)
    }

    @Test
    fun deadBandIsGreyedAndNotTappable() {
        val dead = ladder().copy(
            options = ladder().options + option("sd", "SD", streamId = ""),
        )
        val rows = sheetRowsFor(dead, QualitySheetMode.PLAY, premiumAccess = false, freeQualityCap = "720p")
        val sd = rows.first { it.band == "sd" }
        assertTrue(sd.isDead)
        assertFalse(sd.isRecommended)
    }

    @Test
    fun recommendedBandFallsBackWhen720pIsMissing() {
        val no720 = LadderForScope(
            options = listOf(
                option("1080p", "1080p Full HD"),
                option("480p", "480p"),
            ),
            autoBand = "480p",
            downloadOnlyBands = emptyList(),
        )
        // PLAY always recommends Auto; DOWNLOAD falls to the best free band.
        assertEquals("auto", recommendedBandFor(no720, QualitySheetMode.PLAY, premiumAccess = false, freeQualityCap = "720p"))
        assertEquals("480p", recommendedBandFor(no720, QualitySheetMode.DOWNLOAD, premiumAccess = false, freeQualityCap = "720p"))
        assertNull(recommendedBandFor(LadderForScope.EMPTY, QualitySheetMode.DOWNLOAD, premiumAccess = false, freeQualityCap = "720p"))
    }

    @Test
    fun downloadRecommendedBandPrefersThePickedBand() {
        // 480p beats the ladder's own 720p recommendation when picked.
        assertEquals("480p", downloadRecommendedBand(ladder(), "480p", premiumAccess = false, freeQualityCap = "720p"))
        // A locked pick (1080p over the 720p free cap) falls back.
        assertEquals("720p", downloadRecommendedBand(ladder(), "1080p", premiumAccess = false, freeQualityCap = "720p"))
        // A stale pick and Auto both fall back to the ladder's answer.
        assertEquals("720p", downloadRecommendedBand(ladder(), "4K", premiumAccess = false, freeQualityCap = "720p"))
        assertEquals("720p", downloadRecommendedBand(ladder(), LadderForScope.AUTO, premiumAccess = false, freeQualityCap = "720p"))
        assertEquals("720p", downloadRecommendedBand(ladder(), null, premiumAccess = false, freeQualityCap = "720p"))
        assertNull(downloadRecommendedBand(LadderForScope.EMPTY, "480p", premiumAccess = false, freeQualityCap = "720p"))
    }

    // ── Detail-load follow-up (7 Dec 2026): a Download tap never silently
    // dies ──
    //
    // The build-2826 device proof tapped Download three times on a page
    // whose reload had failed ("Showing saved details") and nothing
    // happened: the reload reset the verdict to NotStarted while the kept
    // layout left the button enabled, and openDownloadSheet returned bare
    // on a non-Ready verdict. The tap now retries the failed load, re-fires
    // a missing prepare, or says there is no verified copy.

    private fun readyPrepare() = DownloadPrepareState.Ready(
        listOf(VerifiedDownloadQuality(quality = "720p", streamId = "h-720p")),
    )

    @Test
    fun downloadTapOpensSheetWhenReadyEvenWithAStaleError() {
        // The verdict is valid for the kept layout — a stale error must
        // not block the sheet.
        assertEquals(DownloadTapAction.OPEN_SHEET, downloadTapAction(readyPrepare(), hasLoadError = true))
        assertEquals(DownloadTapAction.OPEN_SHEET, downloadTapAction(readyPrepare(), hasLoadError = false))
    }

    @Test
    fun downloadTapRetriesTheLoadWhenThePageFailedToLoad() {
        // The failed-reload state itself: NotStarted + error.
        assertEquals(DownloadTapAction.RETRY_LOAD, downloadTapAction(DownloadPrepareState.NotStarted, hasLoadError = true))
        // A prepare still running when the load failed retries too — the
        // verdict it would have answered for is gone with the load.
        assertEquals(DownloadTapAction.RETRY_LOAD, downloadTapAction(DownloadPrepareState.Loading, hasLoadError = true))
        // Even a no-copy verdict bows to the failed load: the verdict
        // belongs to the load that failed, so the load is retried first.
        assertEquals(DownloadTapAction.RETRY_LOAD, downloadTapAction(DownloadPrepareState.None, hasLoadError = true))
    }

    @Test
    fun downloadTapRefiresPrepareWhenNoVerdictAndNoError() {
        assertEquals(DownloadTapAction.REPREPARE, downloadTapAction(DownloadPrepareState.NotStarted, hasLoadError = false))
        assertEquals(DownloadTapAction.REPREPARE, downloadTapAction(DownloadPrepareState.Loading, hasLoadError = false))
    }

    @Test
    fun downloadTapSaysNoCopyWhenPrepareAnsweredEmpty() {
        assertEquals(DownloadTapAction.SHOW_NO_COPY, downloadTapAction(DownloadPrepareState.None, hasLoadError = false))
    }

    @Test
    fun downloadTapMessagesArePlainWords() {
        assertEquals("Couldn't load this title — trying again.", DOWNLOAD_TAP_RETRY_LOAD_MESSAGE)
        assertEquals("No verified copy to save right now.", DOWNLOAD_TAP_NO_COPY_MESSAGE)
        assertEquals("Still checking this download — try again in a moment.", DOWNLOAD_TAP_REPREPARE_MESSAGE)
    }

    // ── P1: the per-episode ladder ──

    private fun episodeGroup(season: String, episode: String, band: String) = OptionGroup(
        season = season,
        episode = episode,
        tiers = listOf(
            LadderTier(
                band = band,
                playable = true,
                copies = 1,
                link = LadderLink(
                    streamId = "h-$season-$episode-$band",
                    playUrl = "http://example.invalid/play/$band",
                    kind = "direct",
                    playable = true,
                    fileSizeBytes = 800_000_000L,
                    mimeType = "video/mp4",
                ),
            ),
        ),
        auto = LadderAuto(band = band),
    )

    @Test
    fun perEpisodeLadderFindsItsOwnEpisodeInAMultiEpisodeSeries() {
        // P1 (report §2): the whole-work lookup returns EMPTY for a
        // multi-episode series, so the detail ladder staged nothing and
        // the player offered no quality switch. The per-episode lookup
        // finds the episode's own ladder instead.
        val groups = listOf(
            episodeGroup("S1", "E1", "720p"),
            episodeGroup("S1", "E2", "480p"),
        )
        val e2 = ladderForEpisodeScope(groups, season = 1, episode = 2, premiumAccess = false, freeQualityCap = "720p")
        assertFalse(e2.isEmpty)
        assertEquals("480p", e2.autoBand)
        assertEquals(listOf("480p"), e2.options.map { it.band })
        // An episode with no group is honestly empty, never another
        // episode's links.
        assertTrue(ladderForEpisodeScope(groups, season = 1, episode = 9, premiumAccess = false, freeQualityCap = "720p").isEmpty)
    }

    @Test
    fun wholeWorkLookupIsEmptyForAMultiEpisodeSeries() {
        // The bug shape, pinned so it cannot come back: the detail
        // screen's whole-work scope is EMPTY once a series has more
        // than one group, which is why the per-episode lookup exists.
        val groups = listOf(
            episodeGroup("S1", "E1", "720p"),
            episodeGroup("S1", "E2", "480p"),
        )
        assertTrue(
            com.raddstream.app.player.QualityLadder.forNumberedScope(groups, null, null).isEmpty,
        )
        // A movie has one group, so the whole-work lookup still works.
        val movieGroup = OptionGroup(
            season = null,
            episode = null,
            tiers = episodeGroup("", "", "720p").tiers,
            auto = LadderAuto(band = "720p"),
        )
        assertEquals(
            listOf("720p"),
            com.raddstream.app.player.QualityLadder.forNumberedScope(
                listOf(movieGroup),
                null,
                null,
            ).options.map { it.band },
        )
    }

    // ── next unwatched episode ──

    private fun print(releaseId: Int, playable: Boolean) = RankedPrint(
        releaseId = releaseId,
        rawTitle = "copy $releaseId",
        descriptor = ReleaseLabelParsing.describe("Title 720p WEB-DL", "720p"),
        languages = listOf("Hindi"),
        sizeBytes = 800_000_000L,
        coverage = CoverageType.WHOLE_WORK,
        season = null,
        episodeFrom = null,
        episodeTo = null,
        links = if (playable) {
            listOf(
                RankedLink(
                    streamId = "h-$releaseId",
                    linkId = releaseId,
                    health = LinkState.ACTIVE,
                    ephemeral = false,
                    resumable = true,
                    playUrl = "http://example.invalid/play/$releaseId",
                    label = "Fast direct",
                    kind = "direct",
                    playability = Playability.STREAM,
                    score = 100,
                ),
            )
        } else {
            emptyList()
        },
    )

    private fun layout(): ReleaseLayout {
        val s1 = SeasonGroup(
            number = 1,
            episodes = listOf(
                EpisodeGroup(season = 1, numberWithinSeason = 1, absoluteNumber = 1, title = "Pilot", prints = listOf(print(1, true))),
                EpisodeGroup(season = 1, numberWithinSeason = 2, absoluteNumber = 2, title = "Second", prints = listOf(print(2, true))),
                EpisodeGroup(season = 1, numberWithinSeason = 3, absoluteNumber = 3, title = "Third", prints = listOf(print(3, false))),
            ),
            packedPrints = emptyList(),
        )
        val s2 = SeasonGroup(
            number = 2,
            episodes = listOf(
                EpisodeGroup(season = 2, numberWithinSeason = 1, absoluteNumber = 4, title = "Return", prints = listOf(print(4, true))),
            ),
            packedPrints = emptyList(),
        )
        return ReleaseLayout(
            isSeriesLike = true,
            seasons = listOf(s1, s2),
            workPrints = emptyList(),
            capabilities = emptyList(),
            officialPrintCount = 4,
            camPrintCount = 0,
            totalPrints = 4,
        )
    }

    @Test
    fun nextUnwatchedSkipsWatchedAndUnplayable() {
        val progress = mapOf(
            (1 to 1) to EpisodeProgress(fraction = 1f, watched = true, remainingLabel = null),
        )
        assertEquals(1 to 2, nextUnwatchedEpisode(layout(), progress))
        // Episode 3 has no playable print, so it is never next.
        // Every playable episode watched: re-watch from the start.
        // (S2 E1 is playable too, so it is marked watched as well —
        // otherwise it, not the re-watch, is next.)
        val allWatched = mapOf(
            (1 to 1) to EpisodeProgress(fraction = 1f, watched = true, remainingLabel = null),
            (1 to 2) to EpisodeProgress(fraction = 1f, watched = true, remainingLabel = null),
            (2 to 1) to EpisodeProgress(fraction = 1f, watched = true, remainingLabel = null),
        )
        assertEquals(1 to 1, nextUnwatchedEpisode(layout(), allWatched))
        // One season only: the season screen's Play Season.
        assertEquals(2 to 1, nextUnwatchedEpisode(layout(), emptyMap(), season = 2))
    }

    @Test
    fun nextUnwatchedIsNullWhenNothingCanPlay() {
        assertNull(nextUnwatchedEpisode(null, emptyMap()))
        val empty = layout().copy(
            seasons = listOf(
                SeasonGroup(
                    number = 1,
                    episodes = listOf(
                        EpisodeGroup(season = 1, numberWithinSeason = 1, absoluteNumber = 1, title = "Pilot", prints = listOf(print(1, false))),
                    ),
                    packedPrints = emptyList(),
                ),
            ),
        )
        assertNull(nextUnwatchedEpisode(empty, emptyMap()))
    }

    // ── free-space gate ──

    @Test
    fun freeSpaceNeedsSizePlusFloor() {
        val oneGb = 1_073_741_824L
        // 2 GB free covers a 1 GB file plus the 500 MB floor.
        assertEquals(FreeSpaceVerdict.Ok, freeSpaceVerdictFor(2_147_483_648L, oneGb))
        // 1 GB free does not: the file needs 1 GB + 500 MB.
        assertEquals(
            FreeSpaceVerdict.NotEnough(oneGb, oneGb),
            freeSpaceVerdictFor(oneGb, oneGb),
        )
    }

    @Test
    fun freeSpaceWithUnknownSizeNeedsOnlyTheFloor() {
        assertEquals(FreeSpaceVerdict.Ok, freeSpaceVerdictFor(600_000_000L, null))
        assertEquals(
            FreeSpaceVerdict.NotEnough(DOWNLOAD_SPACE_FLOOR_BYTES, 400_000_000L),
            freeSpaceVerdictFor(400_000_000L, null),
        )
    }

    @Test
    fun notEnoughSpaceMessageNamesRealNumbers() {
        assertEquals(
            "Not enough space. This needs 1.0 GB, you have 800 MB free.",
            notEnoughSpaceMessage(1_073_741_824L, 838_860_800L),
        )
    }

    // ── Audit Detail #1: BROWSE mode (the Video row's sheet) ──

    @Test
    fun browseSheetLeadsWithAutoAndShowsPlayRows() {
        val rows = sheetRowsFor(ladder(), QualitySheetMode.BROWSE, premiumAccess = false, freeQualityCap = "720p")
        // BROWSE rows are the PLAY rows: Auto leads, then best first.
        assertEquals(listOf("auto", "1080p", "720p", "480p"), rows.map { it.band })
        // And like PLAY, they show data/hour, never a size.
        assertEquals("≈ 3 GB/hour", rows.first { it.band == "1080p" }.dataPerHour)
        assertTrue(rows.all { it.sizeLine == null })
        // A locked row stays visible and greyed, never hidden.
        assertTrue(rows.first { it.band == "1080p" }.isLocked)
    }

    @Test
    fun browseSheetRecommendsTheSelectionNotAuto() {
        val rows = sheetRowsFor(
            ladder(), QualitySheetMode.BROWSE, premiumAccess = false, freeQualityCap = "720p",
            selectedBand = "720p",
        )
        assertEquals(1, rows.count { it.isRecommended })
        assertTrue(rows.first { it.band == "720p" }.isRecommended)
        assertFalse(rows.first { it.band == "auto" }.isRecommended)
    }

    @Test
    fun browseSheetWithNoSelectionRecommendsAuto() {
        val rows = sheetRowsFor(ladder(), QualitySheetMode.BROWSE, premiumAccess = false, freeQualityCap = "720p")
        assertEquals(1, rows.count { it.isRecommended })
        assertTrue(rows.first { it.band == "auto" }.isRecommended)
    }

    @Test
    fun browseSheetStaleSelectionFallsBackToAuto() {
        // A pick the scope no longer offers is not recommended —
        // Auto is, and the row never strands on a dead rung.
        val rows = sheetRowsFor(
            ladder(), QualitySheetMode.BROWSE, premiumAccess = false, freeQualityCap = "720p",
            selectedBand = "2160p",
        )
        assertEquals(1, rows.count { it.isRecommended })
        assertTrue(rows.first { it.band == "auto" }.isRecommended)
    }

    // ── Audit Detail #1: the Video row's value ──

    @Test
    fun videoQualityTextShowsAutoUpToBest() {
        assertEquals("Auto · up to 720p", videoQualityTextFor(ladder(), null))
        assertEquals("Auto · up to 720p", videoQualityTextFor(ladder(), LadderForScope.AUTO))
    }

    @Test
    fun videoQualityTextShowsThePickedBand() {
        assertEquals("1080p", videoQualityTextFor(ladder(), "1080p"))
    }

    @Test
    fun videoQualityTextFallsBackWhenThePickIsStale() {
        assertEquals("Auto · up to 720p", videoQualityTextFor(ladder(), "2160p"))
    }

    @Test
    fun videoQualityTextIsNullWhenNothingPlays() {
        assertNull(videoQualityTextFor(LadderForScope.EMPTY, null))
        val dead = ladder().copy(options = ladder().options.map { it.copy(playsHere = false) })
        assertNull(videoQualityTextFor(dead, null))
    }

    // ── Audit Detail #2: the Download button's label ──

    @Test
    fun downloadLabelNamesBandAndSizeForAMovie() {
        assertEquals(
            "Download · 1080p · 1.0 GB",
            downloadLabelFor(band = "1080p", sizeLine = "1.0 GB", season = null, episode = null, downloaded = false),
        )
    }

    @Test
    fun downloadLabelNamesTheEpisodeForASeries() {
        assertEquals(
            "Download S1:E2 · 720p · 1.3 GB",
            downloadLabelFor(band = "720p", sizeLine = "1.3 GB", season = 1, episode = 2, downloaded = false),
        )
    }

    @Test
    fun downloadLabelOmitsWhatTheServerNeverNamed() {
        // No band, no size: the plain word, never an invented number.
        assertEquals(
            "Download",
            downloadLabelFor(band = null, sizeLine = null, season = null, episode = null, downloaded = false),
        )
        assertEquals(
            "Download S1:E2 · 720p",
            downloadLabelFor(band = "720p", sizeLine = null, season = 1, episode = 2, downloaded = false),
        )
    }

    @Test
    fun downloadLabelSaysDownloadedWhenSaved() {
        assertEquals(
            "✓ Downloaded",
            downloadLabelFor(band = "1080p", sizeLine = "1.0 GB", season = null, episode = null, downloaded = true),
        )
    }

    // ── APP-01 (Phase 4): the first tap plays at once ──

    @Test
    fun firstTapOptionPicksAutosRungWhenItPlays() {
        assertEquals("720p", firstTapOption(ladder())?.band)
    }

    @Test
    fun firstTapOptionFallsBackToFirstPlayableWhenAutoIsDead() {
        val deadAuto = LadderForScope(
            options = listOf(
                option("1080p", "1080p Full HD"),
                option("720p", "720p HD", playsHere = false),
                option("480p", "480p"),
            ),
            autoBand = "720p",
            downloadOnlyBands = emptyList(),
        )
        // Auto's rung cannot play, so the first playable rung in ladder
        // order wins — the tap never opens a sheet to ask.
        assertEquals("1080p", firstTapOption(deadAuto)?.band)
    }

    @Test
    fun firstTapOptionFallsBackWhenAutoIsAbsent() {
        val noAuto = ladder(autoBand = null)
        // No auto pointer: the ladder's first playable rung (1080p here —
        // the ladder is already gate-adjusted in production, so a locked
        // rung can never reach this function through Play).
        assertEquals("1080p", firstTapOption(noAuto)?.band)
    }

    @Test
    fun firstTapOptionIsNullWhenNothingCanPlay() {
        val dead = LadderForScope(
            options = listOf(
                option("1080p", "1080p Full HD", playsHere = false),
                option("720p", "720p HD", playsHere = false),
            ),
            autoBand = "720p",
            downloadOnlyBands = emptyList(),
        )
        assertNull(firstTapOption(dead))
        assertNull(firstTapOption(LadderForScope.EMPTY))
    }

    @Test
    fun firstTapOptionNeverReturnsAProviderPageOrABlankHandle() {
        val pagesOnly = LadderForScope(
            options = listOf(
                option("1080p", "1080p Full HD", isProviderPage = true),
                option("720p", "720p HD", streamId = ""),
            ),
            autoBand = "1080p",
            downloadOnlyBands = emptyList(),
        )
        assertNull(firstTapOption(pagesOnly))
        // A provider page ahead of a real file is skipped, not played.
        val mixed = LadderForScope(
            options = listOf(
                option("1080p", "1080p Full HD", isProviderPage = true),
                option("720p", "720p HD"),
            ),
            autoBand = "1080p",
            downloadOnlyBands = emptyList(),
        )
        assertEquals("720p", firstTapOption(mixed)?.band)
    }

    @Test
    fun selectedRungForReturnsThePickedRungWhenItPlays() {
        assertEquals("720p", selectedRungFor(ladder(), "720p")?.band)
        // Auto resolves to Auto's rung when it plays.
        assertEquals("720p", selectedRungFor(ladder(), "auto")?.band)
        assertEquals("720p", selectedRungFor(ladder(), null)?.band)
        // Unknown, dead, or provider picks never strand the tap — the
        // caller falls through to firstTapOption.
        assertNull(selectedRungFor(ladder(), "weird"))
        val deadPick = LadderForScope(
            options = listOf(option("720p", "720p HD", playsHere = false)),
            autoBand = "720p",
            downloadOnlyBands = emptyList(),
        )
        assertNull(selectedRungFor(deadPick, "720p"))
        val pagePick = LadderForScope(
            options = listOf(option("720p", "720p HD", isProviderPage = true)),
            autoBand = "720p",
            downloadOnlyBands = emptyList(),
        )
        assertNull(selectedRungFor(pagePick, "720p"))
    }

    // ── APP-02 (Phase 4): the selector's chips ──

    @Test
    fun qualityChipsKeepLadderOrderAndMarkLockedNeverHidden() {
        val chips = qualityChipsFor(ladder(), premiumAccess = false, freeQualityCap = "720p")
        assertEquals(listOf("1080p", "720p", "480p"), chips.map { it.band })
        // The locked band stays visible, marked locked — never hidden.
        assertTrue(chips.first { it.band == "1080p" }.isLocked)
        assertFalse(chips.first { it.band == "720p" }.isLocked)
        assertFalse(chips.first { it.band == "480p" }.isLocked)
        // A VIP viewer locks nothing.
        val vip = qualityChipsFor(ladder(), premiumAccess = true, freeQualityCap = "720p")
        assertFalse(vip.any { it.isLocked })
    }

    @Test
    fun qualityChipsOmitDeadBandsAndProviderPages() {
        val withDead = ladder().copy(
            options = ladder().options + listOf(
                option("sd", "SD", streamId = ""),
                option("480p", "480p", streamId = "h-dead", playsHere = false),
            ),
        )
        // The 480p rung is duplicated here (one live, one dead): the live
        // one stays, the dead one is omitted — a chip must never offer a
        // copy that cannot play.
        val chips = qualityChipsFor(withDead, premiumAccess = false, freeQualityCap = "720p")
        assertEquals(listOf("1080p", "720p", "480p"), chips.map { it.band })
        assertEquals(1, chips.count { it.band == "480p" })
        val withPage = ladder().copy(
            options = ladder().options + option("2160p", "4K Ultra HD", isProviderPage = true),
        )
        assertEquals(
            listOf("1080p", "720p", "480p"),
            qualityChipsFor(withPage, premiumAccess = false, freeQualityCap = "720p").map { it.band },
        )
        assertTrue(qualityChipsFor(LadderForScope.EMPTY, premiumAccess = false, freeQualityCap = "720p").isEmpty())
    }

    @Test
    fun qualityChipsTreatNullCapAs480p() {
        // Detail-crash NPE (2026-11-28, Revyl trace): the first downloads
        // emit during DetailViewModel init reached qualityChipsFor with a
        // null cap — the field's initializer had not run yet — and the
        // non-null parameter killed the process. A null cap reads as the
        // shipped "480p" default: same chips, same locks as an explicit
        // "480p" (at 480p, 720p is premium too). Against the pre-fix
        // signature this call does not compile (null into a non-null
        // parameter), which is the same failure in type form.
        val chips = qualityChipsFor(ladder(), premiumAccess = false, freeQualityCap = null)
        val capped = qualityChipsFor(ladder(), premiumAccess = false, freeQualityCap = "480p")
        assertEquals(capped.map { it.band to it.isLocked }, chips.map { it.band to it.isLocked })
        assertTrue(chips.first { it.band == "1080p" }.isLocked)
        assertTrue(chips.first { it.band == "720p" }.isLocked)
        assertFalse(chips.first { it.band == "480p" }.isLocked)
    }

    @Test
    fun resolveSelectedBandKeepsAPlayablePickAndFallsBackToAuto() {
        val chips = qualityChipsFor(ladder(), premiumAccess = false, freeQualityCap = "720p")
        assertEquals("720p", resolveSelectedBand(chips, "720p"))
        // A locked pick, an unknown pick, and no pick all resolve to Auto.
        assertEquals("auto", resolveSelectedBand(chips, "1080p"))
        assertEquals("auto", resolveSelectedBand(chips, "weird"))
        assertEquals("auto", resolveSelectedBand(chips, null))
        assertEquals("auto", resolveSelectedBand(chips, "auto"))
        assertEquals("auto", resolveSelectedBand(emptyList(), "720p"))
    }

    // ── Verified-only downloads (Dec 2026) ──────────────────────────
    //
    // The Download button is the prepare verdict, never the ladder's
    // guess: Loading disables it, Ready enables it, None disables it
    // with a calm "No download available" — and the picker lists only
    // the qualities prepare returned, in the server's order.

    @Test
    fun `preparing download disables the button with the preparing label`() {
        val (label, enabled, hint) = downloadButtonState(
            downloadedUri = null,
            kidsMode = false,
            prepare = DownloadPrepareState.Loading,
            legacyLabel = "Download",
            legacyEnabled = true,
            legacyHint = null,
            isSeriesLike = false,
        )
        assertEquals(DOWNLOAD_PREPARING_LABEL, label)
        assertEquals("Preparing download...", label)
        assertFalse(enabled)
        assertNull(hint)
    }

    @Test
    fun `ready download enables the button with the plain Download label`() {
        val ready = DownloadPrepareState.Ready(
            listOf(VerifiedDownloadQuality("720p", "Show S01 720p.mkv", "tok720", 294_036_824L)),
        )
        val (label, enabled, hint) = downloadButtonState(
            downloadedUri = null,
            kidsMode = false,
            prepare = ready,
            legacyLabel = "Download · 720p",
            legacyEnabled = true,
            legacyHint = null,
            isSeriesLike = false,
        )
        assertEquals("Download", label)
        assertTrue(enabled)
        assertNull(hint)
        // A series names what the tap saves; a movie needs no hint.
        val (_, _, seriesHint) = downloadButtonState(
            downloadedUri = null,
            kidsMode = false,
            prepare = ready,
            legacyLabel = "Download",
            legacyEnabled = true,
            legacyHint = null,
            isSeriesLike = true,
        )
        assertEquals("Save the next episode or the whole season.", seriesHint)
    }

    // Season-scope prepare (Dec 2026): the hint names what the tap can
    // actually save. When the next episode itself verified, both rows
    // are on offer; when only a later episode verified, the sheet
    // offers the whole season alone.

    @Test
    fun `season fallback hint names only the whole season`() {
        val ready = DownloadPrepareState.Ready(
            listOf(VerifiedDownloadQuality("720p", "Show S01E03 720p.mkv", "tok720", 294_036_824L)),
            verifiedEpisode = 1 to 3,
            seasonVerified = true,
        )
        val (_, enabled, hint) = downloadButtonState(
            downloadedUri = null,
            kidsMode = false,
            prepare = ready,
            legacyLabel = "Download",
            legacyEnabled = true,
            legacyHint = null,
            isSeriesLike = true,
            nextEpisode = 1 to 2,
        )
        assertTrue(enabled)
        assertEquals("Save the whole season.", hint)
    }

    @Test
    fun `season hint keeps both rows when the next episode verified`() {
        val ready = DownloadPrepareState.Ready(
            listOf(VerifiedDownloadQuality("720p", "Show S01E02 720p.mkv", "tok720", 294_036_824L)),
            verifiedEpisode = 1 to 2,
            seasonVerified = true,
        )
        val (_, _, hint) = downloadButtonState(
            downloadedUri = null,
            kidsMode = false,
            prepare = ready,
            legacyLabel = "Download",
            legacyEnabled = true,
            legacyHint = null,
            isSeriesLike = true,
            nextEpisode = 1 to 2,
        )
        assertEquals("Save the next episode or the whole season.", hint)
    }

    @Test
    fun `no verified quality disables the button with No download available`() {
        val (label, enabled, hint) = downloadButtonState(
            downloadedUri = null,
            kidsMode = false,
            prepare = DownloadPrepareState.None,
            legacyLabel = "Download",
            legacyEnabled = true,
            legacyHint = null,
            isSeriesLike = false,
        )
        assertEquals(DOWNLOAD_NONE_LABEL, label)
        assertEquals("No download available", label)
        assertFalse(enabled)
        assertEquals("No verified copy to save right now.", hint)
    }

    @Test
    fun `no prepare falls back to the legacy button rules`() {
        val (label, enabled, hint) = downloadButtonState(
            downloadedUri = null,
            kidsMode = false,
            prepare = DownloadPrepareState.NotStarted,
            legacyLabel = "Download · 720p",
            legacyEnabled = true,
            legacyHint = null,
            isSeriesLike = false,
        )
        assertEquals("Download · 720p", label)
        assertTrue(enabled)
        assertNull(hint)
        val (deadLabel, deadEnabled, deadHint) = downloadButtonState(
            downloadedUri = null,
            kidsMode = false,
            prepare = DownloadPrepareState.NotStarted,
            legacyLabel = "Download",
            legacyEnabled = false,
            legacyHint = "Nothing to save for this title.",
            isSeriesLike = false,
        )
        assertEquals("Download", deadLabel)
        assertFalse(deadEnabled)
        assertEquals("Nothing to save for this title.", deadHint)
    }

    @Test
    fun `a downloaded title keeps its legacy label and state`() {
        val (label, enabled, hint) = downloadButtonState(
            downloadedUri = "content://downloaded",
            kidsMode = false,
            prepare = DownloadPrepareState.Loading,
            legacyLabel = "✓ Downloaded",
            legacyEnabled = true,
            legacyHint = "Saved on this device — tap to play it.",
            isSeriesLike = false,
        )
        assertEquals("✓ Downloaded", label)
        assertTrue(enabled)
        assertEquals("Saved on this device — tap to play it.", hint)
    }

    @Test
    fun `kids mode keeps the button disabled with the kids hint`() {
        val (label, enabled, hint) = downloadButtonState(
            downloadedUri = null,
            kidsMode = true,
            prepare = DownloadPrepareState.Ready(
                listOf(VerifiedDownloadQuality("720p", "Show.mkv", "tok", null)),
            ),
            legacyLabel = "Download",
            legacyEnabled = true,
            legacyHint = null,
            isSeriesLike = false,
        )
        assertEquals("Download", label)
        assertFalse(enabled)
        assertEquals("Downloads are off in Kids Mode.", hint)
    }

    @Test
    fun `verified qualities map to picker options in server order with the filename carried`() {
        val options = verifiedDownloadOptions(
            listOf(
                VerifiedDownloadQuality("1080p", "Show 1080p.mkv", "tok1080", 2_000_000_000L),
                VerifiedDownloadQuality("720p", "Show 720p.mkv", "tok720", 294_036_824L),
                VerifiedDownloadQuality("480p", "Show 480p.mkv", "tok480", null),
            ),
        )
        assertEquals(listOf("1080p", "720p", "480p"), options.map { it.band })
        assertEquals(listOf("tok1080", "tok720", "tok480"), options.map { it.streamId })
        assertEquals(
            listOf("Show 1080p.mkv", "Show 720p.mkv", "Show 480p.mkv"),
            options.map { it.fileName },
        )
        assertEquals(listOf(2_000_000_000L, 294_036_824L, null), options.map { it.sizeBytes })
        assertTrue(options.all { !it.isProviderPage })
    }

    @Test
    fun `verified options carry the rung runner-ups for their band`() {
        // Lane 3 (7 Dec 2026): before this the options carried no backups
        // at all, so the tap-time resumable preference never had a
        // candidate — the 2820 device proof restarted every resume.
        val options = verifiedDownloadOptions(
            listOf(
                VerifiedDownloadQuality("1080p", "Show 1080p.mkv", "tok1080", 2_000_000_000L),
                VerifiedDownloadQuality("720p", "Show 720p.mkv", "tok720", 294_036_824L),
            ),
            backupsByBand = mapOf(
                "720p" to listOf("run1", "run2", "run3"),
                "1080p" to listOf("hi1"),
            ),
        )
        assertEquals(listOf("hi1"), options[0].backupHandles)
        assertEquals(listOf("run1", "run2", "run3"), options[1].backupHandles)
    }

    @Test
    fun `verified options keep no backups for a band with no ladder entry`() {
        val options = verifiedDownloadOptions(
            listOf(VerifiedDownloadQuality("720p", "Show 720p.mkv", "tok720", 294_036_824L)),
            backupsByBand = mapOf("1080p" to listOf("hi1")),
        )
        assertEquals(emptyList<String>(), options[0].backupHandles)
    }

    @Test
    fun `a rung backup naming the option itself is not carried twice`() {
        val options = verifiedDownloadOptions(
            listOf(VerifiedDownloadQuality("720p", "Show 720p.mkv", "tok720", 294_036_824L)),
            backupsByBand = mapOf("720p" to listOf("tok720", "run1")),
        )
        assertEquals(listOf("run1"), options[0].backupHandles)
    }

    @Test
    fun `the verified ladder passes the rung backups through to its options`() {
        val ladder = verifiedDownloadLadder(
            listOf(VerifiedDownloadQuality("720p", "Show 720p.mkv", "tok720", 294_036_824L)),
            backupsByBand = mapOf("720p" to listOf("run1", "run2")),
        )
        assertEquals(listOf("run1", "run2"), ladder.options[0].backupHandles)
    }

    @Test
    fun `entries without a quality or a handle are dropped from the picker`() {
        val options = verifiedDownloadOptions(
            listOf(
                VerifiedDownloadQuality(null, "No band.mkv", "tok1", null),
                VerifiedDownloadQuality("  ", "Blank band.mkv", "tok2", null),
                VerifiedDownloadQuality("720p", "No handle.mkv", null, null),
                VerifiedDownloadQuality("720p", "Blank handle.mkv", "   ", null),
                VerifiedDownloadQuality("480p", "Show 480p.mkv", "tok480", null),
            ),
        )
        assertEquals(listOf("480p"), options.map { it.band })
        assertEquals(listOf("tok480"), options.map { it.streamId })
    }

    @Test
    fun `the verified picker lists only the returned qualities`() {
        val ladder = verifiedDownloadLadder(
            listOf(
                VerifiedDownloadQuality("720p", "Show 720p.mkv", "tok720", 294_036_824L),
                VerifiedDownloadQuality("480p", "Show 480p.mkv", "tok480", null),
            ),
        )
        val rows = sheetRowsFor(
            ladder,
            QualitySheetMode.DOWNLOAD,
            premiumAccess = false,
            freeQualityCap = "720p",
        )
        assertEquals(listOf("720p", "480p"), rows.map { it.band })
        assertEquals(listOf("tok720", "tok480"), rows.map { it.option?.streamId })
        assertEquals(listOf("Show 720p.mkv", "Show 480p.mkv"), rows.map { it.option?.fileName })
        assertTrue(rows.none { it.isDead })
    }

    // ── Inline download progress (Dec 2026, spacious progress lane) ──

    private fun download(
        id: String,
        handle: String,
        state: DeviceDownloadState,
        bytesDownloaded: Long = 0L,
        bytesTotal: Long = 0L,
        printLabel: String = "720p HD",
        failureReason: String? = null,
        stalled: Boolean = false,
    ) = DeviceDownload(
        id = id,
        title = "Toy Story 5",
        printLabel = printLabel,
        state = state,
        bytesDownloaded = bytesDownloaded,
        bytesTotal = bytesTotal,
        localUri = null,
        handle = handle,
        mimeType = "video/mp4",
        fileName = "toy-story-5.mp4",
        failureReason = failureReason,
        stalled = stalled,
    )

    private fun progress(
        id: String = "d1",
        handle: String = "tok720",
        state: DeviceDownloadState = DeviceDownloadState.DOWNLOADING,
        percent: Int? = 58,
        stalled: Boolean = false,
        failureReason: String? = null,
    ) = DetailDownloadProgress(
        id = id,
        handle = handle,
        label = "720p HD",
        state = state,
        progress = percent?.let { it / 100f },
        percent = percent,
        bytesDownloaded = 376_000_000L,
        bytesTotal = 646_000_000L,
        failureReason = failureReason,
        stalled = stalled,
    )

    @Test
    fun `the active download is the moving row, not a paused or landed one`() {
        val rows = listOf(
            download("d-ready", "tok1080", DeviceDownloadState.READY, 1_000L, 1_000L, "1080p Full HD"),
            download("d-paused", "tok480", DeviceDownloadState.PAUSED, 100L, 1_000L, "480p"),
            download("d-moving", "tok720", DeviceDownloadState.DOWNLOADING, 376_000_000L, 646_000_000L),
        )
        val active = activeDownloadForTitle(rows, setOf("tok720", "tok480", "tok1080"))
        assertEquals("d-moving", active?.id)
        assertEquals(58, active?.percent)
        assertEquals(376_000_000L, active?.bytesDownloaded)
        assertEquals(646_000_000L, active?.bytesTotal)
    }

    @Test
    fun `a queued row outranks a paused one, a paused one outranks a failed one`() {
        val rows = listOf(
            download("d-failed", "tok720", DeviceDownloadState.FAILED, 100L, 1_000L),
            download("d-paused", "tok720", DeviceDownloadState.PAUSED, 200L, 1_000L),
        )
        assertEquals("d-paused", activeDownloadForTitle(rows, setOf("tok720"))?.id)
        val queued = listOf(
            download("d-paused", "tok720", DeviceDownloadState.PAUSED, 200L, 1_000L),
            download("d-queued", "tok720", DeviceDownloadState.QUEUED, 0L, 1_000L),
        )
        assertEquals("d-queued", activeDownloadForTitle(queued, setOf("tok720"))?.id)
    }

    @Test
    fun `a landed file alone is no progress row, and another title never matches`() {
        val ready = listOf(
            download("d-ready", "tok720", DeviceDownloadState.READY, 646_000_000L, 646_000_000L),
        )
        assertNull(activeDownloadForTitle(ready, setOf("tok720")))
        val moving = listOf(
            download("d-moving", "tok-other", DeviceDownloadState.DOWNLOADING, 10L, 100L),
        )
        assertNull(activeDownloadForTitle(moving, setOf("tok720")))
        assertNull(activeDownloadForTitle(moving, emptySet()))
    }

    @Test
    fun `the projection keeps the real numbers and falls back to the title for a blank label`() {
        val row = download(
            "d1", "tok720", DeviceDownloadState.DOWNLOADING,
            bytesDownloaded = 376_000_000L, bytesTotal = 646_000_000L,
            printLabel = "",
        )
        val mapped = detailDownloadProgressFor(row)
        assertEquals("Toy Story 5", mapped.label)
        assertEquals(0.58f, mapped.progress!!, 0.01f)
        assertEquals(58, mapped.percent)
        val unknownTotal = download("d2", "tok720", DeviceDownloadState.DOWNLOADING, 10L, 0L)
        val unknown = detailDownloadProgressFor(unknownTotal)
        assertNull(unknown.progress)
        assertNull(unknown.percent)
    }

    @Test
    fun `the per-handle map carries every rung including a landed one`() {
        val rows = listOf(
            download("d-ready", "tok1080", DeviceDownloadState.READY, 1_000L, 1_000L, "1080p Full HD"),
            download("d-moving", "tok720", DeviceDownloadState.DOWNLOADING, 376_000_000L, 646_000_000L),
            download("d-other", "tok-nope", DeviceDownloadState.DOWNLOADING, 1L, 2L),
        )
        val byHandle = downloadProgressByHandleFor(rows, setOf("tok720", "tok1080"))
        assertEquals(setOf("tok720", "tok1080"), byHandle.keys)
        assertEquals(DeviceDownloadState.READY, byHandle["tok1080"]?.state)
        assertEquals(58, byHandle["tok720"]?.percent)
    }

    @Test
    fun `the tap action follows the state - pause, resume, retry, play, none`() {
        assertEquals(
            DetailDownloadAction.PAUSE,
            detailDownloadActionFor(progress(state = DeviceDownloadState.DOWNLOADING), hasLocalUri = false),
        )
        assertEquals(
            DetailDownloadAction.PAUSE,
            detailDownloadActionFor(progress(state = DeviceDownloadState.QUEUED), hasLocalUri = false),
        )
        assertEquals(
            DetailDownloadAction.RESUME,
            detailDownloadActionFor(progress(state = DeviceDownloadState.PAUSED), hasLocalUri = false),
        )
        assertEquals(
            DetailDownloadAction.RETRY,
            detailDownloadActionFor(progress(state = DeviceDownloadState.FAILED), hasLocalUri = false),
        )
        assertEquals(
            DetailDownloadAction.RETRY,
            detailDownloadActionFor(progress(state = DeviceDownloadState.PARTIAL), hasLocalUri = false),
        )
        assertEquals(
            DetailDownloadAction.PLAY_LOCAL,
            detailDownloadActionFor(progress(state = DeviceDownloadState.READY), hasLocalUri = true),
        )
        assertEquals(
            DetailDownloadAction.NONE,
            detailDownloadActionFor(progress(state = DeviceDownloadState.READY), hasLocalUri = false),
        )
        assertEquals(DetailDownloadAction.NONE, detailDownloadActionFor(null, hasLocalUri = false))
    }

    @Test
    fun `the morph text and state label spell each state in plain words`() {
        assertEquals("58%", downloadMorphTextFor(progress(percent = 58)))
        assertEquals("Downloading", downloadMorphTextFor(progress(percent = null)))
        assertEquals("Queued", downloadMorphTextFor(progress(state = DeviceDownloadState.QUEUED)))
        assertEquals("Paused", downloadMorphTextFor(progress(state = DeviceDownloadState.PAUSED)))
        assertEquals("Retry", downloadMorphTextFor(progress(state = DeviceDownloadState.FAILED)))
        assertEquals("Downloaded", downloadMorphTextFor(progress(state = DeviceDownloadState.READY)))
        assertEquals("Downloading", detailDownloadStateLabel(progress()))
        assertEquals("Paused", detailDownloadStateLabel(progress(state = DeviceDownloadState.PAUSED)))
        assertEquals("Download failed", detailDownloadStateLabel(progress(state = DeviceDownloadState.FAILED)))
        assertEquals("Partially saved", detailDownloadStateLabel(progress(state = DeviceDownloadState.PARTIAL)))
        assertTrue(downloadMorphDescriptionFor(progress()).contains("58 percent"))
        assertTrue(downloadMorphDescriptionFor(progress(state = DeviceDownloadState.PAUSED)).contains("Tap to resume"))
    }

    @Test
    fun `the throttle publishes presence, row and state changes at once`() {
        // Nothing to nothing: quiet.
        assertFalse(shouldPublishDownloadProgress(null, null, 0L, 1_000L))
        // A download appearing or disappearing never waits out a throttle.
        val moving = progress()
        assertTrue(shouldPublishDownloadProgress(null, moving, 0L, 1_000L))
        assertTrue(shouldPublishDownloadProgress(moving, null, 1_000L, 1_001L))
        // A state change publishes at once, even inside the gap.
        assertTrue(
            shouldPublishDownloadProgress(moving, moving.copy(state = DeviceDownloadState.PAUSED), 1_000L, 1_001L),
        )
        // A different row publishes at once.
        assertTrue(
            shouldPublishDownloadProgress(moving, moving.copy(id = "d2"), 1_000L, 1_001L),
        )
        // A stall flag change publishes at once.
        assertTrue(
            shouldPublishDownloadProgress(moving, moving.copy(stalled = true), 1_000L, 1_001L),
        )
    }

    @Test
    fun `the throttle holds percent-only changes inside the gap and releases them after it`() {
        val at58 = progress(percent = 58)
        val at59 = progress(percent = 59)
        // 50 ms after the last publish: a percent tick waits.
        assertFalse(shouldPublishDownloadProgress(at58, at59, lastPublishMs = 1_000L, nowMs = 1_050L))
        // 100 ms after: it publishes.
        assertTrue(shouldPublishDownloadProgress(at58, at59, lastPublishMs = 1_000L, nowMs = 1_100L))
        // The same percent twice in a row never publishes.
        assertFalse(shouldPublishDownloadProgress(at58, at58.copy(), lastPublishMs = 1_000L, nowMs = 5_000L))
    }

    @Test
    fun `the throttle publishes bytes moving on a total-less download and holds them inside the gap`() {
        // 9 Dec 2026 (unknown-size completion, G6): a download with no
        // total has no percent at all — null from the first byte to the
        // last — so bytes moving is its only progress signal, and the
        // Detail row would otherwise freeze at the first bytes value.
        val at376 = progress(percent = null).copy(
            progress = null, bytesDownloaded = 376_000_000L, bytesTotal = 0L,
        )
        val at400 = at376.copy(bytesDownloaded = 400_000_000L)
        // 50 ms after the last publish: a bytes tick waits, like a percent tick.
        assertFalse(shouldPublishDownloadProgress(at376, at400, lastPublishMs = 1_000L, nowMs = 1_050L))
        // 100 ms after: it publishes.
        assertTrue(shouldPublishDownloadProgress(at376, at400, lastPublishMs = 1_000L, nowMs = 1_100L))
        // Unchanged bytes never publish, however late the tick.
        assertFalse(shouldPublishDownloadProgress(at376, at376.copy(), lastPublishMs = 1_000L, nowMs = 5_000L))
    }

    // ── Season quality switch (Dec 2026): one band per episode ──

    /** A ladder of direct files only (no HLS), Auto pointing at 720p. */
    private fun fileLadder(autoBand: String? = "720p") = LadderForScope(
        options = listOf(
            option("1080p", "1080p Full HD", sizeBytes = 1_073_741_824L, copies = 3),
            option("720p", "720p HD"),
            option("480p", "480p", sizeBytes = 800_000_000L),
        ),
        autoBand = autoBand,
        downloadOnlyBands = emptyList(),
    )

    @Test
    fun episodeBandPrefOutranksWorkPickAndAuto() {
        val ladder = fileLadder()
        // The episode's own pick wins over the work pick and Auto.
        assertEquals("1080p", resolveEpisodePlayBand(ladder, "1080p", "720p", dataSaver = false, onWifi = true))
        // The work pick wins over Auto when the episode has no pick.
        assertEquals("480p", resolveEpisodePlayBand(ladder, null, "480p", dataSaver = false, onWifi = true))
        // Auto resolves to its own pointer when nothing is picked.
        assertEquals("720p", resolveEpisodePlayBand(ladder, null, LadderForScope.AUTO, dataSaver = false, onWifi = true))
        assertEquals("720p", resolveEpisodePlayBand(ladder, null, null, dataSaver = false, onWifi = true))
    }

    @Test
    fun episodeBandStalePickFallsThroughToAuto() {
        val ladder = fileLadder()
        // A pick naming a band this episode has no copy in is ignored.
        assertEquals("720p", resolveEpisodePlayBand(ladder, "2160p", null, dataSaver = false, onWifi = true))
        // A stale work pick falls through the same way.
        assertEquals("720p", resolveEpisodePlayBand(ladder, null, "2160p", dataSaver = false, onWifi = true))
    }

    @Test
    fun episodeBandDataSaverCapsAutoButNeverAnExplicitPick() {
        val ladder = fileLadder()
        // Mobile data + Data Saver: Auto starts at 480p.
        assertEquals("480p", resolveEpisodePlayBand(ladder, null, null, dataSaver = true, onWifi = false))
        // An explicit pick is the viewer's decision — never capped.
        assertEquals("1080p", resolveEpisodePlayBand(ladder, "1080p", null, dataSaver = true, onWifi = false))
        assertEquals("1080p", resolveEpisodePlayBand(ladder, null, "1080p", dataSaver = true, onWifi = false))
        // On Wi-Fi, Data Saver does not cap Auto.
        assertEquals("720p", resolveEpisodePlayBand(ladder, null, null, dataSaver = true, onWifi = true))
        // Data Saver off: no cap on mobile data either.
        assertEquals("720p", resolveEpisodePlayBand(ladder, null, null, dataSaver = false, onWifi = false))
    }

    @Test
    fun episodeBandDataSaverKeepsItsBandWhenNo480pExists() {
        val no480 = LadderForScope(
            options = listOf(option("1080p", "1080p Full HD"), option("720p", "720p HD")),
            autoBand = "720p",
            downloadOnlyBands = emptyList(),
        )
        // No 480p rung to cap to: Auto keeps its own band.
        assertEquals("720p", resolveEpisodePlayBand(no480, null, null, dataSaver = true, onWifi = false))
    }

    @Test
    fun episodeBandResolvesAnHlsAutoPointer() {
        // The test ladder's 480p rung is an HLS playlist; when Auto
        // points at it, the band still resolves — the sheet can play
        // it, and the chip names it.
        assertEquals("480p", resolveEpisodePlayBand(ladder(autoBand = "480p"), null, null, dataSaver = false, onWifi = true))
    }

    @Test
    fun episodeBandIsNullWhenNothingCanPlay() {
        assertNull(resolveEpisodePlayBand(LadderForScope.EMPTY, null, null, dataSaver = false, onWifi = true))
        val providerOnly = LadderForScope(
            options = listOf(option("720p", "720p HD", isProviderPage = true)),
            autoBand = "720p",
            downloadOnlyBands = emptyList(),
        )
        assertNull(resolveEpisodePlayBand(providerOnly, null, null, dataSaver = false, onWifi = true))
    }

    @Test
    fun episodeChipLabelNamesThePickOrAuto() {
        val ladder = fileLadder()
        assertEquals("1080p", episodePlayBandChipLabel(ladder, "1080p", null, dataSaver = false, onWifi = true))
        assertEquals("Auto · 720p", episodePlayBandChipLabel(ladder, null, null, dataSaver = false, onWifi = true))
        assertEquals("Auto · 480p", episodePlayBandChipLabel(ladder, null, null, dataSaver = true, onWifi = false))
        assertNull(episodePlayBandChipLabel(LadderForScope.EMPTY, null, null, dataSaver = false, onWifi = true))
    }

    @Test
    fun batchRecommendedBandPrefers720pAndCapsOnMobileData() {
        val bands = listOf("1080p", "720p", "480p")
        assertEquals("720p", batchRecommendedBand(bands, dataSaver = false, onWifi = true))
        // Mobile data + Data Saver: the season default drops to 480p.
        assertEquals("480p", batchRecommendedBand(bands, dataSaver = true, onWifi = false))
        // No 720p anywhere: the best band every episode shares.
        assertEquals("1080p", batchRecommendedBand(listOf("1080p", "480p"), dataSaver = false, onWifi = true))
        assertNull(batchRecommendedBand(emptyList(), dataSaver = false, onWifi = true))
    }

    @Test
    fun nextEpisodeWithCopySkipsEpisodesWithoutOne() {
        val hasCopy: (Int, Int) -> Boolean = { season, episode ->
            // S1 E2 has no copy; every other episode does.
            !(season == 1 && episode == 2)
        }
        assertEquals(1 to 3, nextEpisodeWithCopy(layout(), 1, 1, hasCopy))
        // From S1 E3, the next copy is in season 2.
        assertEquals(2 to 1, nextEpisodeWithCopy(layout(), 1, 3, hasCopy))
        // Nothing after the last episode.
        assertNull(nextEpisodeWithCopy(layout(), 2, 1, hasCopy))
        // Nothing has a copy at all.
        assertNull(nextEpisodeWithCopy(layout(), 1, 1) { _, _ -> false })
        // No layout at all.
        assertNull(nextEpisodeWithCopy(null, 1, 1, hasCopy))
    }
}
