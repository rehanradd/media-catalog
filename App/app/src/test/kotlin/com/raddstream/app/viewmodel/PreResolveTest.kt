package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.CoverageType
import com.raddstream.app.network.models.LinkState
import com.raddstream.app.network.models.Playability
import com.raddstream.app.network.models.ReleaseDetail
import com.raddstream.app.network.models.ReleaseLabelParsing
import com.raddstream.app.network.models.SourceDetail
import com.raddstream.app.player.LadderForScope
import com.raddstream.app.player.QualityOption
import java.io.IOException
import java.net.SocketTimeoutException
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

/**
 * Gap A2: the pre-resolve warms exactly the link Play would press, and a
 * cached bundle is reused only for its own print inside a short window.
 */
class PreResolveTest {

    private fun movieLayout(): ReleaseLayout {
        val low = ReleaseDetail(id = 11, quality = "480p")
        val high = ReleaseDetail(id = 22, quality = "1080p")
        return ReleaseLayoutBuilder.build("movie", listOf(low, high))
    }

    @Test
    fun `best print is the highest ranked print`() {
        val best = bestPrintOf(movieLayout())

        assertEquals(22, best?.releaseId)
    }

    @Test
    fun `no layout means no best print`() {
        assertNull(bestPrintOf(null))
    }

    // ── Salaar (2026-11-13): Auto respects VIP status ─────────────────────

    @Test
    fun `best playable print is the best free print for a free viewer`() {
        assertEquals(
            11,
            bestPlayablePrintOf(movieLayout(), premiumAccess = false, freeQualityCap = "720p")?.releaseId,
        )
    }

    @Test
    fun `best playable print keeps the raw best for a premium viewer`() {
        assertEquals(
            22,
            bestPlayablePrintOf(movieLayout(), premiumAccess = true, freeQualityCap = "720p")?.releaseId,
        )
    }

    @Test
    fun `best playable print is null when no free print remains`() {
        val layout = ReleaseLayoutBuilder.build(
            "movie",
            listOf(ReleaseDetail(id = 22, quality = "1080p")),
        )

        assertNull(bestPlayablePrintOf(layout, premiumAccess = false, freeQualityCap = "720p"))
        assertEquals(22, bestPlayablePrintOf(layout, premiumAccess = true, freeQualityCap = "720p")?.releaseId)
    }

    @Test
    fun `best playable print under a 480p cap demotes 720p too`() {
        val layout = ReleaseLayoutBuilder.build(
            "movie",
            listOf(
                ReleaseDetail(id = 31, quality = "720p"),
                ReleaseDetail(id = 11, quality = "480p"),
            ),
        )

        assertEquals(11, bestPlayablePrintOf(layout, premiumAccess = false, freeQualityCap = "480p")?.releaseId)
    }

    @Test
    fun `salaar free viewer gets 720p never the refused 4k print`() {
        val layout = ReleaseLayoutBuilder.build(
            "movie",
            listOf(
                ReleaseDetail(id = 1318138, quality = "2160p"),
                ReleaseDetail(id = 1318132, quality = "720p"),
            ),
        )

        // The raw best is the 4K print — the one the server refuses to
        // bundle for a free caller. Auto must never point at it.
        assertEquals(1318138, bestPrintOf(layout)?.releaseId)
        assertEquals(
            1318132,
            bestPlayablePrintOf(layout, premiumAccess = false, freeQualityCap = "720p")?.releaseId,
        )
        assertEquals(
            1318138,
            bestPlayablePrintOf(layout, premiumAccess = true, freeQualityCap = "720p")?.releaseId,
        )
    }

    @Test
    fun `fresh cache for the same print is reused`() {
        assertTrue(isPreresolveFresh(cachedReleaseId = 22, cachedAtMs = 1_000L, releaseId = 22, nowMs = 60_000L))
    }

    @Test
    fun `cache for another print is never reused`() {
        assertFalse(isPreresolveFresh(cachedReleaseId = 11, cachedAtMs = 1_000L, releaseId = 22, nowMs = 2_000L))
    }

    @Test
    fun `stale cache is never reused`() {
        assertFalse(
            isPreresolveFresh(
                cachedReleaseId = 22,
                cachedAtMs = 1_000L,
                releaseId = 22,
                nowMs = 1_000L + PRERESOLVE_FRESH_MS + 1L,
            ),
        )
    }

    @Test
    fun `no cached time means nothing cached`() {
        assertFalse(isPreresolveFresh(cachedReleaseId = 22, cachedAtMs = null, releaseId = 22, nowMs = 2_000L))
    }

    // ── Gap A2 follow-up: the scope warm ─────────────────────────────────────

    private fun rung(band: String, handle: String, playsHere: Boolean) = QualityOption(
        band = band,
        title = band,
        streamId = handle,
        playUrl = "https://raddstream.duckdns.org/api/v1/stream?id=$handle",
        sizeBytes = null,
        backupHandles = emptyList(),
        playsHere = playsHere,
        resumable = true,
        copies = 1,
        isProviderPage = false,
    )

    @Test
    fun `scope warm takes the auto rung handle`() {
        val ladder = LadderForScope(
            options = listOf(rung("720p", "h720", true), rung("480p", "h480", true)),
            autoBand = "720p",
            downloadOnlyBands = emptyList(),
        )

        assertEquals("h720", scopeWarmHandle(ladder))
    }

    @Test
    fun `scope warm skips a download-only auto rung`() {
        val ladder = LadderForScope(
            options = listOf(rung("1080p", "h1080", false)),
            autoBand = "1080p",
            downloadOnlyBands = listOf("1080p"),
        )

        assertNull(scopeWarmHandle(ladder))
    }

    @Test
    fun `scope warm is null for an empty ladder`() {
        assertNull(scopeWarmHandle(LadderForScope.EMPTY))
    }

    @Test
    fun `scope warm never warms a gated auto rung for a free viewer`() {
        val ladder = LadderForScope(
            options = listOf(rung("1080p", "h1080", true), rung("720p", "h720", true)),
            autoBand = "1080p",
            downloadOnlyBands = emptyList(),
        )

        assertEquals("h720", scopeWarmHandle(ladder, premiumAccess = false, freeQualityCap = "720p"))
        assertEquals("h1080", scopeWarmHandle(ladder, premiumAccess = true, freeQualityCap = "720p"))
    }

    @Test
    fun `scope warm is null when the gate leaves nothing playable`() {
        val ladder = LadderForScope(
            options = listOf(rung("1080p", "h1080", true)),
            autoBand = "1080p",
            downloadOnlyBands = emptyList(),
        )

        assertNull(scopeWarmHandle(ladder, premiumAccess = false, freeQualityCap = "720p"))
        assertEquals("h1080", scopeWarmHandle(ladder, premiumAccess = true, freeQualityCap = "720p"))
    }

    // ── Gap A2 follow-up: the fallback's runner-ups ──────────────────────────

    private fun streamSource(handle: String) = SourceDetail(
        streamId = handle,
        playUrl = "https://raddstream.duckdns.org/api/v1/stream?id=$handle",
        playability = "stream",
        status = "active",
        kind = "direct",
    )

    private fun onePrintWithCopies(vararg handles: String): RankedPrint {
        val release = ReleaseDetail(
            id = 22,
            quality = "720p",
            sources = handles.map { streamSource(it) },
        )
        val layout = ReleaseLayoutBuilder.build("movie", listOf(release))
        return bestPrintOf(layout)!!
    }

    private fun pageLink(handle: String) = RankedLink(
        streamId = handle,
        linkId = null,
        health = LinkState.ACTIVE,
        ephemeral = false,
        resumable = false,
        playUrl = "https://raddstream.duckdns.org/api/v1/stream?id=$handle",
        label = "Page",
        kind = "external",
        playability = Playability.WEBVIEW,
        score = 0,
    )

    private fun deadLink(handle: String) = RankedLink(
        streamId = handle,
        linkId = null,
        health = LinkState.DEAD,
        ephemeral = false,
        resumable = false,
        playUrl = "https://raddstream.duckdns.org/api/v1/stream?id=$handle",
        label = "Standard",
        kind = "direct",
        playability = Playability.STREAM,
        score = 0,
    )

    @Test
    fun `sibling backups are the print's other playable copies`() {
        val print = onePrintWithCopies("h1", "h2", "h3")
        val chosen = print.links.first { it.streamId == "h1" }

        assertEquals(listOf("h2", "h3"), siblingBackupHandles(print, chosen))
    }

    @Test
    fun `sibling backups never include a page or a dead copy`() {
        val print = onePrintWithCopies("h1", "h2")
            .copy(links = onePrintWithCopies("h1", "h2").links + listOf(pageLink("hp"), deadLink("hd")))
        val chosen = print.links.first { it.streamId == "h1" }

        assertEquals(listOf("h2"), siblingBackupHandles(print, chosen))
    }

    @Test
    fun `sibling backups dedupe and cap at five`() {
        val print = onePrintWithCopies("h1", "h2", "h3", "h4", "h5", "h6", "h7", "h8")
        val chosen = print.links.first { it.streamId == "h1" }

        assertEquals(listOf("h2", "h3", "h4", "h5", "h6"), siblingBackupHandles(print, chosen))
    }

    @Test
    fun `sibling backups are empty for a lone copy`() {
        val print = onePrintWithCopies("h1")
        val chosen = print.links.first()

        assertTrue(siblingBackupHandles(print, chosen).isEmpty())
    }

    // Appetize FAILED 2 (2026-11-12): the first detail load failed transiently
    // and a manual Retry always loaded fully, so the load retries itself —
    // but only for failures a retry can cure.

    private fun httpError(code: Int): HttpException =
        HttpException(Response.error<Any>(code, "x".toResponseBody("text/plain".toMediaType())))

    @Test
    fun `transient detail errors are IO failures and retryable HTTP statuses`() {
        assertTrue(isTransientDetailError(IOException("connection reset")))
        assertTrue(isTransientDetailError(SocketTimeoutException("timed out")))
        assertTrue(isTransientDetailError(httpError(429)))
        assertTrue(isTransientDetailError(httpError(500)))
        assertTrue(isTransientDetailError(httpError(503)))
        // Session 156 (2026-11-13): the provider throws IllegalStateException
        // when the catalog client has no server URL yet — a first-call-only
        // failure that heals on re-call, so it retries like any other
        // first-call failure instead of failing the tap outright.
        assertTrue(
            isTransientDetailError(
                IllegalStateException("Connect to a catalog server first."),
            ),
        )
    }

    @Test
    fun `deterministic detail errors never retry`() {
        assertFalse(isTransientDetailError(httpError(400)))
        assertFalse(isTransientDetailError(httpError(403)))
        assertFalse(isTransientDetailError(httpError(404)))
    }

    @Test
    fun `detail backoff is short then settles`() {
        assertEquals(600L, detailLoadBackoffMs(1))
        assertEquals(1_500L, detailLoadBackoffMs(2))
        assertEquals(1_500L, detailLoadBackoffMs(3))
    }

    @Test
    fun `detail load retries at most four times with two null retries`() {
        // Session 156 (2026-11-13): four attempts, not three — S3 showed a
        // first tap dying with no request on the wire and the retry window
        // closing before the connection recovered.
        assertEquals(4, DETAIL_LOAD_MAX_ATTEMPTS)
        assertEquals(2, DETAIL_LOAD_NULL_RETRIES)
    }

    @Test
    fun `playV2 ceilings give the server room under load`() {
        assertEquals(10_000L, PRERESOLVE_TIMEOUT_MS)
        assertEquals(6_000L, PLAY_V2_TIMEOUT_MS)
        assertTrue(PLAY_V2_TIMEOUT_MS < PRERESOLVE_TIMEOUT_MS)
    }

    // ── Salaar (2026-11-12): step down from a gated print ───────────────────

    @Test
    fun `step-down picks the best allowed print after a gated one fails`() {
        val layout = movieLayout()
        val failed = bestPrintOf(layout)!!

        assertEquals(22, failed.releaseId)
        assertEquals(11, stepDownPrint(layout, failed, premiumAccess = false, freeQualityCap = "720p")?.releaseId)
    }

    @Test
    fun `step-down is null when no allowed print remains`() {
        val layout = ReleaseLayoutBuilder.build(
            "movie",
            listOf(ReleaseDetail(id = 22, quality = "1080p")),
        )
        val failed = bestPrintOf(layout)!!

        assertNull(stepDownPrint(layout, failed, premiumAccess = false, freeQualityCap = "720p"))
    }

    @Test
    fun `step-down never runs for a premium caller`() {
        val layout = movieLayout()
        val failed = bestPrintOf(layout)!!

        assertNull(stepDownPrint(layout, failed, premiumAccess = true, freeQualityCap = "720p"))
    }

    @Test
    fun `step-down under a 480p cap demotes 720p too`() {
        val layout = ReleaseLayoutBuilder.build(
            "movie",
            listOf(
                ReleaseDetail(id = 31, quality = "720p"),
                ReleaseDetail(id = 11, quality = "480p"),
            ),
        )
        val failed = bestPrintOf(layout)!!

        assertEquals(31, failed.releaseId)
        assertEquals(11, stepDownPrint(layout, failed, premiumAccess = false, freeQualityCap = "480p")?.releaseId)
    }

    // ── Salaar (2026-11-12): never start on a server-gated rung ─────────────

    private fun pageRung(band: String, handle: String) = QualityOption(
        band = band,
        title = band,
        streamId = handle,
        playUrl = "https://raddstream.duckdns.org/api/v1/stream?id=$handle",
        sizeBytes = null,
        backupHandles = emptyList(),
        playsHere = true,
        resumable = true,
        copies = 1,
        isProviderPage = true,
    )

    @Test
    fun `playStartPrint passes a free print through unchanged`() {
        val layout = movieLayout()
        val free = bestPrintOf(ReleaseLayoutBuilder.build("movie", listOf(ReleaseDetail(id = 11, quality = "480p"))))!!

        assertEquals(11, playStartPrint(layout, free, premiumAccess = false, freeQualityCap = "720p")?.releaseId)
    }

    @Test
    fun `playStartPrint steps a locked best print down to the free one`() {
        // Salaar: the best print is 1080p (gated for a free viewer) and the layout
        // also carries a 480p print — Play must start on the 480p, never mint the
        // 1080p and never show the VIP lock.
        val layout = movieLayout()
        val best = bestPrintOf(layout)!!
        assertEquals(22, best.releaseId)

        assertEquals(11, playStartPrint(layout, best, premiumAccess = false, freeQualityCap = "720p")?.releaseId)
    }

    @Test
    fun `playStartPrint returns null when the lock leaves nothing free`() {
        val layout = ReleaseLayoutBuilder.build("movie", listOf(ReleaseDetail(id = 22, quality = "1080p")))
        val best = bestPrintOf(layout)!!

        assertNull(playStartPrint(layout, best, premiumAccess = false, freeQualityCap = "720p"))
    }

    @Test
    fun `playStartPrint never steps a premium viewer down`() {
        val layout = movieLayout()
        val best = bestPrintOf(layout)!!

        assertEquals(22, playStartPrint(layout, best, premiumAccess = true, freeQualityCap = "720p")?.releaseId)
    }

    @Test
    fun `stepDownRung takes the best free rung that plays here`() {
        val ladder = LadderForScope(
            options = listOf(
                rung("2160p", "h2160", true),
                rung("1080p", "h1080", true),
                rung("720p", "h720", true),
                rung("480p", "h480", true),
            ),
            autoBand = "2160p",
            downloadOnlyBands = emptyList(),
        )

        assertEquals("720p", stepDownRung(ladder, failed = rung("2160p", "h2160", true), premiumAccess = false, freeQualityCap = "720p")?.band)
    }

    @Test
    fun `stepDownRung skips provider pages and download-only rungs`() {
        val ladder = LadderForScope(
            options = listOf(
                pageRung("720p", "h720page"),
                rung("1080p", "h1080", false),
                rung("480p", "h480", true),
            ),
            autoBand = "2160p",
            downloadOnlyBands = listOf("1080p"),
        )

        assertEquals("480p", stepDownRung(ladder, failed = rung("2160p", "h2160", true), premiumAccess = false, freeQualityCap = "720p")?.band)
    }

    @Test
    fun `stepDownRung is null when no free rung plays here`() {
        val ladder = LadderForScope(
            options = listOf(rung("2160p", "h2160", true), rung("1080p", "h1080", true)),
            autoBand = "2160p",
            downloadOnlyBands = emptyList(),
        )

        assertNull(stepDownRung(ladder, failed = rung("2160p", "h2160", true), premiumAccess = false, freeQualityCap = "720p"))
    }

    @Test
    fun `stepDownRung is null for a premium caller`() {
        val ladder = LadderForScope(
            options = listOf(rung("720p", "h720", true), rung("480p", "h480", true)),
            autoBand = "2160p",
            downloadOnlyBands = emptyList(),
        )

        assertNull(stepDownRung(ladder, failed = rung("2160p", "h2160", true), premiumAccess = true, freeQualityCap = "720p"))
    }

    // ── Session 153: the gate trusts the live VIP pass ───────────────────

    @Test
    fun `quality VIP needs both the entitlement and a live pass`() {
        assertTrue(qualityVipAccess(serverVip = true, hasLiveVipPass = true))
        assertFalse(qualityVipAccess(serverVip = true, hasLiveVipPass = false))
        assertFalse(qualityVipAccess(serverVip = false, hasLiveVipPass = true))
        assertFalse(qualityVipAccess(serverVip = false, hasLiveVipPass = false))
    }

    @Test
    fun `a gated Auto rung is still Auto when the server pointer is nulled`() {
        // The gate removed 2160p/1080p and nulled autoBand; the effective
        // band is the first rung that plays (720p). The old autoBand check
        // would have called this rung "not Auto".
        val ladder = LadderForScope(
            options = listOf(rung("720p", "h720", true), rung("480p", "h480", true)),
            autoBand = null,
            downloadOnlyBands = emptyList(),
        )

        assertEquals("720p", ladder.effectiveAutoBand)
        assertTrue(isAutoRung(ladder, rung("720p", "h720", true)))
        assertFalse(isAutoRung(ladder, rung("480p", "h480", true)))
    }

    @Test
    fun `an ungated Auto rung is the server pointer`() {
        val ladder = LadderForScope(
            options = listOf(rung("2160p", "h2160", true), rung("720p", "h720", true)),
            autoBand = "2160p",
            downloadOnlyBands = emptyList(),
        )

        assertTrue(isAutoRung(ladder, rung("2160p", "h2160", true)))
        assertFalse(isAutoRung(ladder, rung("720p", "h720", true)))
    }

    @Test
    fun `rungForBand finds the winner band and nothing else`() {
        val ladder = LadderForScope(
            options = listOf(rung("720p", "h720", true), rung("480p", "h480", true)),
            autoBand = null,
            downloadOnlyBands = emptyList(),
        )

        assertEquals("h720", rungForBand(ladder, "720p")?.streamId)
        assertNull(rungForBand(ladder, "2160p"))
        assertNull(rungForBand(ladder, ""))
    }

    @Test
    fun `a null detail gets two retries`() {
        assertEquals(2, DETAIL_LOAD_NULL_RETRIES)
    }

    // ── Pre-resolve better (2026-11-13): the seed waits out a linger ──────

    @Test
    fun `the seed linger is three seconds`() {
        // Long enough to outlast a flinch — a carousel swipe or a mistap
        // leaves within a second or two — and short enough that a viewer
        // who stays still gets the seed well before they tap Play.
        assertEquals(3_000L, PREVIEW_SEED_LINGER_MS)
    }

    @Test
    fun `a fresh bundle on wifi still wants its seed after the linger`() {
        assertTrue(
            shouldSeedAfterLinger(
                cachedReleaseId = 22, cachedAtMs = 1_000L, releaseId = 22,
                onWifi = true, nowMs = 4_000L,
            ),
        )
    }

    @Test
    fun `no seed when the device left wifi during the linger`() {
        assertFalse(
            shouldSeedAfterLinger(
                cachedReleaseId = 22, cachedAtMs = 1_000L, releaseId = 22,
                onWifi = false, nowMs = 4_000L,
            ),
        )
    }

    @Test
    fun `no seed when a newer load superseded the bundle during the linger`() {
        assertFalse(
            shouldSeedAfterLinger(
                cachedReleaseId = 11, cachedAtMs = 1_000L, releaseId = 22,
                onWifi = true, nowMs = 4_000L,
            ),
        )
    }

    @Test
    fun `no seed when the bundle aged out during the linger`() {
        assertFalse(
            shouldSeedAfterLinger(
                cachedReleaseId = 22, cachedAtMs = 1_000L, releaseId = 22,
                onWifi = true, nowMs = 1_000L + PRERESOLVE_FRESH_MS + 1L,
            ),
        )
    }

    @Test
    fun `a bundle is fresh at exactly the reuse window and stale one millisecond later`() {
        assertTrue(
            isPreresolveFresh(
                cachedReleaseId = 22, cachedAtMs = 1_000L, releaseId = 22,
                nowMs = 1_000L + PRERESOLVE_FRESH_MS,
            ),
        )
        assertFalse(
            isPreresolveFresh(
                cachedReleaseId = 22, cachedAtMs = 1_000L, releaseId = 22,
                nowMs = 1_000L + PRERESOLVE_FRESH_MS + 1L,
            ),
        )
    }

    // ── Batch C: the warm-on-tap guard ──────────────────────────────────

    @Test
    fun `a fresh handle warms`() {
        assertTrue(shouldWarmHandle("h1", null))
    }

    @Test
    fun `a blank handle warms nothing`() {
        assertFalse(shouldWarmHandle("", null))
        assertFalse(shouldWarmHandle("   ", "h1"))
    }

    @Test
    fun `a handle warmed once is not warmed again`() {
        assertFalse(shouldWarmHandle("h1", "h1"))
    }

    @Test
    fun `a different handle warms even after another was warmed`() {
        assertTrue(shouldWarmHandle("h2", "h1"))
    }

    // ── Verified-only downloads (Dec 2026) ──────────────────────────
    //
    // Prepare verifies the print the Download button would save: the
    // movie's best print, a series' next episode's own print — never
    // another episode's, and never a locked print for a free viewer
    // when a free print of the same episode can play.

    private fun episodePrint(releaseId: Int, quality: String) = RankedPrint(
        releaseId = releaseId,
        rawTitle = "$quality copy",
        descriptor = ReleaseLabelParsing.describe(releaseTitle = "A Show", quality = quality),
        languages = emptyList(),
        sizeBytes = null,
        coverage = CoverageType.SINGLE_EPISODE,
        season = null,
        episodeFrom = null,
        episodeTo = null,
        links = listOf(
            RankedLink(
                streamId = "h-$releaseId",
                linkId = null,
                health = LinkState.ACTIVE,
                ephemeral = false,
                resumable = true,
                playUrl = "https://raddstream.duckdns.org/api/v1/stream?id=h-$releaseId",
                label = "Standard",
                kind = "direct",
                playability = Playability.BOTH,
                score = 100,
            ),
        ),
    )

    private fun seriesLayout(prints: List<RankedPrint>) = ReleaseLayout(
        isSeriesLike = true,
        seasons = listOf(
            SeasonGroup(
                number = 1,
                episodes = listOf(
                    EpisodeGroup(
                        season = 1,
                        numberWithinSeason = 2,
                        absoluteNumber = 2,
                        title = "Episode 2",
                        prints = prints,
                    ),
                ),
                packedPrints = emptyList(),
            ),
        ),
        workPrints = emptyList(),
        capabilities = emptyList(),
        officialPrintCount = 0,
        camPrintCount = 0,
        totalPrints = prints.size,
    )

    @Test
    fun `download prepare picks the movie's best free print`() {
        assertEquals(
            11,
            downloadPreparePrint(movieLayout(), nextEpisode = null, premiumAccess = false, freeQualityCap = "720p")?.releaseId,
        )
        assertEquals(
            22,
            downloadPreparePrint(movieLayout(), nextEpisode = null, premiumAccess = true, freeQualityCap = "720p")?.releaseId,
        )
    }

    @Test
    fun `download prepare is null with no layout`() {
        assertNull(downloadPreparePrint(null, nextEpisode = null, premiumAccess = true, freeQualityCap = "720p"))
    }

    @Test
    fun `download prepare picks the next episode's own print for a series`() {
        val layout = seriesLayout(listOf(episodePrint(31, "720p"), episodePrint(32, "1080p")))
        // A premium caller keeps the episode's raw best.
        assertEquals(
            32,
            downloadPreparePrint(layout, nextEpisode = 1 to 2, premiumAccess = true, freeQualityCap = "720p")?.releaseId,
        )
        // A free caller gets the episode's best free print, never the locked 1080p.
        assertEquals(
            31,
            downloadPreparePrint(layout, nextEpisode = 1 to 2, premiumAccess = false, freeQualityCap = "720p")?.releaseId,
        )
    }

    @Test
    fun `download prepare is null when the next episode has no print and there is no pack`() {
        val layout = seriesLayout(emptyList())
        assertNull(downloadPreparePrint(layout, nextEpisode = 1 to 2, premiumAccess = true, freeQualityCap = "720p"))
    }

    // ── Season-scope prepare (Dec 2026) ─────────────────────────────────
    //
    // The Revyl finding: a series season showed "No verified copy" when
    // the next episode had none, even though later episodes did. The
    // fallback probes the season's other episodes in order until one
    // verifies — it never names another episode's print for the next
    // episode, never probes a packed-only episode, and never probes
    // more than the cap.

    private fun seasonWithEpisodes(vararg episodes: EpisodeGroup) = SeasonGroup(
        number = 1,
        episodes = episodes.toList(),
        packedPrints = emptyList(),
    )

    private fun episode(number: Int, vararg prints: RankedPrint) = EpisodeGroup(
        season = 1,
        numberWithinSeason = number,
        absoluteNumber = number,
        title = "Episode $number",
        prints = prints.toList(),
    )

    @Test
    fun `season fallback probes later episodes in order skipping the next one`() {
        val season = seasonWithEpisodes(
            episode(1, episodePrint(11, "720p")),
            episode(2, episodePrint(21, "720p")),
            episode(3, episodePrint(31, "720p")),
            episode(4, episodePrint(41, "720p")),
        )
        val probes = seasonFallbackPrints(season, nextEpisode = 1 to 2, premiumAccess = false, freeQualityCap = "720p")
        assertEquals(listOf(1 to 1, 1 to 3, 1 to 4), probes.map { it.first })
        assertEquals(listOf(11, 31, 41), probes.map { it.second.releaseId })
    }

    @Test
    fun `season fallback skips packed-only episodes`() {
        val packed = episodePrint(21, "720p").copy(coverage = CoverageType.SEASON_PACK)
        val season = seasonWithEpisodes(
            episode(1, episodePrint(11, "720p")),
            episode(2, packed),
            episode(3, episodePrint(31, "720p")),
        )
        val probes = seasonFallbackPrints(season, nextEpisode = 1 to 1, premiumAccess = false, freeQualityCap = "720p")
        assertEquals(listOf(1 to 3), probes.map { it.first })
        assertEquals(listOf(31), probes.map { it.second.releaseId })
    }

    @Test
    fun `season fallback skips episodes with no keepable print`() {
        val unkeepable = episodePrint(21, "720p").copy(links = emptyList())
        val season = seasonWithEpisodes(
            episode(1, episodePrint(11, "720p")),
            episode(2, unkeepable),
            episode(3, episodePrint(31, "720p")),
        )
        val probes = seasonFallbackPrints(season, nextEpisode = 1 to 1, premiumAccess = false, freeQualityCap = "720p")
        assertEquals(listOf(1 to 3), probes.map { it.first })
        assertEquals(listOf(31), probes.map { it.second.releaseId })
    }

    @Test
    fun `season fallback caps the probe count`() {
        val season = seasonWithEpisodes(
            episode(1, episodePrint(11, "720p")),
            episode(2, episodePrint(21, "720p")),
            episode(3, episodePrint(31, "720p")),
            episode(4, episodePrint(41, "720p")),
            episode(5, episodePrint(51, "720p")),
            episode(6, episodePrint(61, "720p")),
        )
        val probes = seasonFallbackPrints(
            season, nextEpisode = 1 to 1, premiumAccess = false, freeQualityCap = "720p", maxProbes = 2,
        )
        assertEquals(listOf(1 to 2, 1 to 3), probes.map { it.first })
    }

    @Test
    fun `season fallback follows the picked band`() {
        val season = seasonWithEpisodes(
            episode(1, episodePrint(11, "720p")),
            episode(2, episodePrint(21, "480p"), episodePrint(22, "720p")),
        )
        val probes = seasonFallbackPrints(
            season, nextEpisode = 1 to 1, premiumAccess = false, freeQualityCap = "720p", band = "720p",
        )
        assertEquals(listOf(1 to 2), probes.map { it.first })
        assertEquals(listOf(22), probes.map { it.second.releaseId })
    }

    @Test
    fun `season episode prepare print is null with no keepable print`() {
        val unkeepable = episode(1, episodePrint(11, "720p").copy(links = emptyList()))
        assertNull(seasonEpisodePreparePrint(unkeepable, premiumAccess = false, freeQualityCap = "720p"))
    }

    // ── 6 Dec 2026: the prepare follows the picked band ──────────────────
    // The Revyl re-test picked 720p and Download still queued the 4K copy:
    // the prepare was computed once at load for the best print and never
    // followed the selection. A picked band verifies that band's print.

    private fun threeBandMovieLayout() = ReleaseLayoutBuilder.build(
        "movie",
        listOf(
            ReleaseDetail(id = 11, quality = "480p"),
            ReleaseDetail(id = 33, quality = "720p"),
            ReleaseDetail(id = 22, quality = "1080p"),
        ),
    )

    @Test
    fun `download prepare follows the picked 720p band for a movie`() {
        assertEquals(
            33,
            downloadPreparePrint(
                threeBandMovieLayout(), nextEpisode = null,
                premiumAccess = false, freeQualityCap = "720p", band = "720p",
            )?.releaseId,
        )
    }

    @Test
    fun `download prepare follows the picked band for a premium viewer`() {
        assertEquals(
            22,
            downloadPreparePrint(
                threeBandMovieLayout(), nextEpisode = null,
                premiumAccess = true, freeQualityCap = "720p", band = "1080p",
            )?.releaseId,
        )
    }

    @Test
    fun `download prepare falls back to the best print when the picked band has no print`() {
        // movieLayout has only 480p (11) and 1080p (22) — no 720p print.
        assertEquals(
            11,
            downloadPreparePrint(
                movieLayout(), nextEpisode = null,
                premiumAccess = false, freeQualityCap = "720p", band = "720p",
            )?.releaseId,
        )
        assertEquals(
            22,
            downloadPreparePrint(
                movieLayout(), nextEpisode = null,
                premiumAccess = true, freeQualityCap = "720p", band = "720p",
            )?.releaseId,
        )
    }

    @Test
    fun `download prepare treats auto as no band`() {
        assertEquals(
            11,
            downloadPreparePrint(
                movieLayout(), nextEpisode = null,
                premiumAccess = false, freeQualityCap = "720p", band = "auto",
            )?.releaseId,
        )
        assertEquals(
            11,
            downloadPreparePrint(
                movieLayout(), nextEpisode = null,
                premiumAccess = false, freeQualityCap = "720p", band = null,
            )?.releaseId,
        )
    }

    @Test
    fun `download prepare follows the picked band for a series episode`() {
        val layout = seriesLayout(listOf(episodePrint(31, "720p"), episodePrint(32, "1080p")))
        assertEquals(
            31,
            downloadPreparePrint(
                layout, nextEpisode = 1 to 2,
                premiumAccess = false, freeQualityCap = "720p", band = "720p",
            )?.releaseId,
        )
        assertEquals(
            32,
            downloadPreparePrint(
                layout, nextEpisode = 1 to 2,
                premiumAccess = true, freeQualityCap = "720p", band = "1080p",
            )?.releaseId,
        )
        // A free pick of the locked 1080p band falls back to the
        // episode's best free print — never a locked print, never null.
        assertEquals(
            31,
            downloadPreparePrint(
                layout, nextEpisode = 1 to 2,
                premiumAccess = false, freeQualityCap = "720p", band = "1080p",
            )?.releaseId,
        )
    }

    // ── S-11 (8 Dec 2026): pre-resolve ALL ladder rungs ────────────────
    //
    // The detail-open pre-resolve covered only the best print, so any other
    // rung tap re-paid playV2 plus buffering. The rung pass resolves one
    // best print per band (VIP-gated), the next episode's print, and warms
    // the ladder handles the rung taps navigate on — and the 120 s window
    // refreshes while the page is open.

    @Test
    fun `rung prints are one best print per band minus the top print`() {
        val layout = threeBandMovieLayout()
        // A free viewer: the 1080p band has no free print, so only 480p
        // survives beside the 720p top print.
        assertEquals(
            listOf(11),
            rungPrintsToPreresolve(layout, premiumAccess = false, freeQualityCap = "720p", excludeReleaseId = 33)
                .map { it.releaseId },
        )
        // A premium viewer: both other bands survive, whatever the order.
        assertEquals(
            setOf(33, 11),
            rungPrintsToPreresolve(layout, premiumAccess = true, freeQualityCap = "720p", excludeReleaseId = 22)
                .map { it.releaseId }.toSet(),
        )
    }

    @Test
    fun `rung prints are capped and empty without a layout`() {
        val layout = threeBandMovieLayout()
        assertEquals(
            1,
            rungPrintsToPreresolve(layout, premiumAccess = true, freeQualityCap = "720p", excludeReleaseId = 22, max = 1).size,
        )
        assertTrue(
            rungPrintsToPreresolve(null, premiumAccess = true, freeQualityCap = "720p", excludeReleaseId = null).isEmpty(),
        )
    }

    @Test
    fun `next episode print is the episode's own best print`() {
        val layout = seriesLayout(listOf(episodePrint(31, "720p"), episodePrint(32, "1080p")))
        assertEquals(
            32,
            nextEpisodePrintToPreresolve(layout, nextEpisode = 1 to 2, premiumAccess = true, freeQualityCap = "720p")?.releaseId,
        )
        assertEquals(
            31,
            nextEpisodePrintToPreresolve(layout, nextEpisode = 1 to 2, premiumAccess = false, freeQualityCap = "720p")?.releaseId,
        )
    }

    @Test
    fun `next episode print is null without an episode or a playable copy`() {
        val layout = seriesLayout(listOf(episodePrint(31, "720p"), episodePrint(32, "1080p")))
        assertNull(nextEpisodePrintToPreresolve(layout, nextEpisode = null, premiumAccess = true, freeQualityCap = "720p"))
        assertNull(nextEpisodePrintToPreresolve(layout, nextEpisode = 1 to 9, premiumAccess = true, freeQualityCap = "720p"))
        // A page-only episode has nothing to resolve: warming it would
        // spend a playV2 on a print Play can never start.
        val pageOnly = seriesLayout(listOf(episodePrint(31, "720p").copy(links = listOf(pageLink("hp")))))
        assertNull(nextEpisodePrintToPreresolve(pageOnly, nextEpisode = 1 to 2, premiumAccess = true, freeQualityCap = "720p"))
    }

    @Test
    fun `rung warm handles are the playable VIP-allowed rungs only`() {
        val ladder = LadderForScope(
            options = listOf(
                rung("1080p", "h1080", true),
                rung("720p", "h720", true),
                rung("480p", "h480", true),
                pageRung("720p", "h720page"),
                rung("2160p", "h2160", false),
            ),
            autoBand = "720p",
            downloadOnlyBands = listOf("2160p"),
        )
        // A free viewer never warms the locked 1080p rung or the page.
        assertEquals(
            listOf("h720", "h480"),
            rungWarmHandles(ladder, premiumAccess = false, freeQualityCap = "720p"),
        )
        assertEquals(
            listOf("h1080", "h720", "h480"),
            rungWarmHandles(ladder, premiumAccess = true, freeQualityCap = "720p"),
        )
        assertTrue(rungWarmHandles(LadderForScope.EMPTY, premiumAccess = true, freeQualityCap = "720p").isEmpty())
        assertEquals(1, rungWarmHandles(ladder, premiumAccess = true, freeQualityCap = "720p", max = 1).size)
    }

    @Test
    fun `the refresh fires after ninety seconds and never for a future bundle`() {
        assertEquals(90_000L, PRERESOLVE_REFRESH_AFTER_MS)
        assertEquals(2, PRERESOLVE_MAX_REFRESHES)
        assertEquals(4, PRERESOLVE_MAX_EXTRA_PRINTS)
        assertEquals(8, PRERESOLVE_MAX_WARM_HANDLES)
        assertEquals(30_000L, PRERESOLVE_HANDLE_WARM_TIMEOUT_MS)
        assertTrue(shouldRefreshPreresolve(cachedAtMs = null, nowMs = 2_000L))
        assertFalse(shouldRefreshPreresolve(cachedAtMs = 1_000L, nowMs = 1_000L + PRERESOLVE_REFRESH_AFTER_MS))
        assertTrue(shouldRefreshPreresolve(cachedAtMs = 1_000L, nowMs = 1_000L + PRERESOLVE_REFRESH_AFTER_MS + 1L))
        assertFalse(shouldRefreshPreresolve(cachedAtMs = 5_000L, nowMs = 1_000L))
    }

    // ── MM top-10 #6: the remembered server ─────────────────────────────

    private fun twoPrintLayout(): ReleaseLayout =
        ReleaseLayoutBuilder.build(
            "movie",
            listOf(
                ReleaseDetail(id = 11, quality = "480p", sources = listOf(streamSource("h480"))),
                ReleaseDetail(id = 22, quality = "1080p", sources = listOf(streamSource("h1080"))),
            ),
        )

    @Test
    fun `remembered print wins when it can still play`() {
        val remembered = RememberedPrint(releaseId = 11, streamId = "h480", band = "480p")

        assertEquals(
            11,
            preferredPrintOf(twoPrintLayout(), remembered, premiumAccess = false, freeQualityCap = "720p")?.releaseId,
        )
    }

    @Test
    fun `remembered print wins for a premium viewer at 1080p`() {
        val remembered = RememberedPrint(releaseId = 22, streamId = "h1080", band = "1080p")

        assertEquals(
            22,
            preferredPrintOf(twoPrintLayout(), remembered, premiumAccess = true, freeQualityCap = "720p")?.releaseId,
        )
    }

    @Test
    fun `remembered print is ignored when premium-locked for a free viewer`() {
        val remembered = RememberedPrint(releaseId = 22, streamId = "h1080", band = "1080p")

        assertNull(
            preferredPrintOf(twoPrintLayout(), remembered, premiumAccess = false, freeQualityCap = "720p"),
        )
    }

    @Test
    fun `remembered print is ignored when it left the layout`() {
        val remembered = RememberedPrint(releaseId = 99, streamId = "h99", band = "720p")

        assertNull(
            preferredPrintOf(twoPrintLayout(), remembered, premiumAccess = true, freeQualityCap = "720p"),
        )
    }

    @Test
    fun `remembered print is ignored when null`() {
        assertNull(
            preferredPrintOf(twoPrintLayout(), null, premiumAccess = true, freeQualityCap = "720p"),
        )
    }

    @Test
    fun `remembered print is ignored when the layout is null`() {
        val remembered = RememberedPrint(releaseId = 11, streamId = "h480", band = "480p")

        assertNull(
            preferredPrintOf(null, remembered, premiumAccess = true, freeQualityCap = "720p"),
        )
    }
}
