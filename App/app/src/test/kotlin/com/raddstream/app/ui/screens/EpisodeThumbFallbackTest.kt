package com.raddstream.app.ui.screens

import android.content.Context
import android.graphics.drawable.ColorDrawable
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.test.core.app.ApplicationProvider
import coil3.ImageLoader
import coil3.asImage
import coil3.decode.DataSource
import coil3.intercept.Interceptor
import coil3.request.ErrorResult
import coil3.request.ImageResult
import coil3.request.SuccessResult
import com.raddstream.app.images.PosterUrlPolicy
import com.raddstream.app.ui.components.CatalogImage
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.EpisodeGroup
import org.junit.Assert
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Audit Q19 (Dec 2026): One Piece S4 E92's thumb showed the retry icon
 * while the work's poster was alive. The episode still — pool[9] of the
 * detail's backdrops, an `/api/v1/art` URL resolving to a dead imgbb.fit
 * host (403) — failed to load, and the row never fell through to the
 * poster because the chain branched on blankness, not on load outcome:
 * a non-blank dead still stranded the row on the error slot. The fix is
 * the fall-through: when the still has definitively failed, the row
 * tries the poster instead.
 *
 * The tests use the fake-loader pattern from
 * CatalogImageLoadingDeadlineTest (a short-circuit interceptor, no
 * network, frozen clock advanced by hand) — not the hook-timing
 * approach the parked pass-5 test used. TMDb hosts are used because
 * ArtUrlPolicy allows them without a configured server host, so the
 * request is built and the fake loader is consulted; an example.test
 * URL would be refused by the policy and fall back before any fetch
 * runs. The display URL wraps TMDb hosts through wsrv, so the
 * interceptor decodes the direct URL back before deciding.
 *
 * Runs on the JVM under Robolectric because this project has no emulator
 * image. Requires an x86_64 runner (Robolectric has no Linux/aarch64
 * native runtime).
 */
@RunWith(RobolectricTestRunner::class)
class EpisodeThumbFallbackTest {

    @get:Rule
    val compose = createComposeRule()

    private val stillUrl = "https://image.tmdb.org/t/p/w500/still-dead.jpg"
    private val posterUrl = "https://image.tmdb.org/t/p/w500/poster-live.jpg"

    /**
     * Short-circuit interceptor: the still always fails, the poster
     * succeeds unless [failPosterToo] — no network ever runs. Records
     * every requested URL (wsrv-wrapped) so the test can prove which
     * art the row actually tried.
     */
    private class FailStillInterceptor(
        private val still: String,
        private val failPosterToo: Boolean = false,
        val calls: MutableList<String> = mutableListOf(),
    ) : Interceptor {
        override suspend fun intercept(chain: Interceptor.Chain): ImageResult {
            val data = chain.request.data.toString()
            calls += data
            val direct = PosterUrlPolicy.directUrlOfWsrv(data) ?: data
            return if (direct == still || failPosterToo) {
                ErrorResult(null, chain.request, IllegalStateException("art dead"))
            } else {
                SuccessResult(ColorDrawable().asImage(), chain.request, DataSource.NETWORK)
            }
        }
    }

    private fun loaderFor(interceptor: Interceptor): ImageLoader {
        val context = ApplicationProvider.getApplicationContext<Context>()
        return ImageLoader.Builder(context).components { add(interceptor) }.build()
    }

    private fun episode(still: String?) = EpisodeGroup(
        season = 4,
        numberWithinSeason = 92,
        absoluteNumber = 92,
        title = null,
        prints = emptyList(),
        stillUrl = still,
    )

    private fun directOf(url: String): String =
        PosterUrlPolicy.directUrlOfWsrv(url) ?: url

    private fun retryNodeCount(): Int =
        compose.onAllNodesWithContentDescription("Retry loading image")
            .fetchSemanticsNodes().size

    private fun fallbackLabelCount(): Int =
        compose.onAllNodesWithText("E92").fetchSemanticsNodes().size

    @Test
    fun deadStillFallsThroughToPoster() {
        compose.mainClock.autoAdvance = false
        val interceptor = FailStillInterceptor(stillUrl)
        compose.setContent {
            RaddStreamTheme {
                EpisodeListRow(
                    episode = episode(stillUrl),
                    isWatched = false,
                    isNext = true,
                    onPlay = {},
                    onDownload = {},
                    posterUrl = posterUrl,
                    imageLoader = loaderFor(interceptor),
                    forceLoad = true,
                )
            }
        }
        // The still fails (its two immediate auto-retries are spent at
        // once), the row falls through to the poster, and the poster
        // succeeds: the poster URL is requested, and the still's error
        // slot — retry button and "E92" fallback label — is gone,
        // because the success paints the image instead.
        runCatching {
            compose.waitUntil(5_000) {
                interceptor.calls.any { directOf(it) == posterUrl }
            }
        }
        Assert.assertTrue(
            "poster never requested; calls=${interceptor.calls}",
            interceptor.calls.any { directOf(it) == posterUrl },
        )
        runCatching { compose.waitUntil(5_000) { retryNodeCount() == 0 } }
        Assert.assertEquals(
            "retry button still showing after the poster loaded",
            0,
            retryNodeCount(),
        )
        runCatching { compose.waitUntil(5_000) { fallbackLabelCount() == 0 } }
        Assert.assertEquals(
            "fallback label still showing after the poster loaded",
            0,
            fallbackLabelCount(),
        )
    }

    @Test
    fun deadStillAndDeadPosterShowsPosterErrorSlot() {
        compose.mainClock.autoAdvance = false
        val interceptor = FailStillInterceptor(stillUrl, failPosterToo = true)
        compose.setContent {
            RaddStreamTheme {
                EpisodeListRow(
                    episode = episode(stillUrl),
                    isWatched = false,
                    isNext = true,
                    onPlay = {},
                    onDownload = {},
                    posterUrl = posterUrl,
                    imageLoader = loaderFor(interceptor),
                    forceLoad = true,
                )
            }
        }
        // Both fail: the row still falls through to the poster (it is
        // requested), and ends on the poster's error slot — retry button
        // and "E92" label — not a blank tile and not a loop.
        runCatching {
            compose.waitUntil(5_000) {
                interceptor.calls.any { directOf(it) == posterUrl }
            }
        }
        Assert.assertTrue(
            "poster never requested; calls=${interceptor.calls}",
            interceptor.calls.any { directOf(it) == posterUrl },
        )
        compose.waitForIdle()
        Assert.assertEquals(
            "poster error slot should show its retry button",
            1,
            retryNodeCount(),
        )
        Assert.assertEquals(
            "poster error slot should show the E92 fallback label",
            1,
            fallbackLabelCount(),
        )
    }

    @Test
    fun loadFailedHookFiresExactlyOnce() {
        compose.mainClock.autoAdvance = false
        val interceptor = FailStillInterceptor(stillUrl)
        var reports = 0
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(
                    url = stillUrl,
                    contentDescription = "Still",
                    fallbackLabel = "E92",
                    imageLoader = loaderFor(interceptor),
                    allowAnyHost = true,
                    forceLoad = true,
                    onLoadFailed = { reports++ },
                )
            }
        }
        // The immediate retries are spent at once, so the hook fires.
        runCatching { compose.waitUntil(5_000) { reports == 1 } }
        Assert.assertEquals("hook should fire once on definitive failure", 1, reports)
        // Past the 20 s delayed retry the fetch goes out again and
        // fails again — the hook must not report the same URL twice.
        // The 30 s loading deadline cannot fire inside this window:
        // the delayed retry's own deadline restarts with its request.
        compose.mainClock.advanceTimeBy(21_000)
        runCatching { compose.waitUntil(5_000) { interceptor.calls.size >= 4 } }
        compose.waitForIdle()
        Assert.assertEquals(
            "hook fired again after the delayed retry; calls=${interceptor.calls}",
            1,
            reports,
        )
    }
}
