package com.raddstream.app.ui.screens

import android.content.Context
import android.graphics.Bitmap
import android.graphics.drawable.BitmapDrawable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.test.core.app.ApplicationProvider
import coil3.Image
import coil3.ImageLoader
import coil3.asImage
import coil3.decode.DataSource
import coil3.fetch.Fetcher
import coil3.intercept.Interceptor
import coil3.request.ImageResult
import coil3.request.Options
import coil3.request.SuccessResult
import com.raddstream.app.images.PosterUrlPolicy
import com.raddstream.app.ui.components.CatalogImage
import com.raddstream.app.ui.theme.RaddStreamTheme
import com.raddstream.app.viewmodel.EpisodeGroup
import java.io.IOException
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
 * HARNESS (the parked pass-5 hook test, three failures, is the lesson
 * here — read it before touching this file):
 *
 * - This uses the v2 createComposeRule API and drives the virtual clock
 *   EXPLICITLY with advanceTimeBy steps — never waitUntil. With the
 *   clock frozen (the shimmer's infinite transition), waitUntil
 *   advances the main clock by a frame ONLY when autoAdvance is true,
 *   so no frame ever runs during the wait, no recomposition ever
 *   re-issues the next attempt after onError bumps `attempt`, and the
 *   chain stalls after the first error (v1 run 46870690478: exactly
 *   one interceptor call, hook calls 0). The v2 rule's
 *   StandardTestDispatcher queues main-dispatcher work instead of
 *   running it at once, so advanceTimeBy(0) runs the queued initial
 *   composition and each 500 ms step runs the frames that let each
 *   onError bump recompose and re-issue the next attempt, while the
 *   fake settles each attempt at once on Coil's own dispatcher (real
 *   threads, not the test clock). No Thread.sleep, no waitUntil, no
 *   wall-clock loop — the clock is virtual throughout.
 * - The error slot's nodes are read from the UNMERGED tree. The slot
 *   lives inside SubcomposeAsyncImage, whose semantics are cleared
 *   until a bitmap loads (the run-7 ShimmerBox pattern), so a
 *   merged-tree query misses the retry button and the fallback label
 *   even while the slot is showing — that is exactly what killed the
 *   pass-5 v2 attempt (run 46705850720: "MC" present in the unmerged
 *   tree only). CatalogImageLoadingDeadlineTest documents the same
 *   trap.
 * - The still fails through a THROWING FETCHER, not through an
 *   interceptor returning ErrorResult. Round 3 (run 46874670323)
 *   proved the difference: an interceptor-returned ErrorResult never
 *   reaches the composable's onError under these conditions — the
 *   chain stalls after the first call, hook 0 — while a fetcher that
 *   throws settles the chain (the pass-5 v2 run showed the error slot
 *   with exactly that shape, and the deadline test's factory is
 *   consulted the same way). The two fall-through tests passed in
 *   rounds 2–3 ONLY because their 8 s loading deadline fired inside
 *   the 20 s driven window — the hook fired on the deadline, not on
 *   the error — so each test now also asserts the fall-through
 *   happened before the 8 s deadline, which pins the error path and
 *   would fail loudly on a deadline-only pass. Round 5 (run
 *   46879081563) then showed the throwing fetcher stalls the same
 *   way — the probe proved the factory IS consulted (once, for the
 *   still), so the fetch runs and the error is produced, but it is
 *   never delivered to onError. The remaining suspects are the
 *   background dispatcher starved of real time (40 virtual steps
 *   elapse in ~100 ms real — see [driveUntil]) and the interceptor's
 *   presence (the probe below is the factory-only control).
 * - The poster succeeds through a short-circuit interceptor (the
 *   SuccessResult construction copied from
 *   WsrvFallbackInterceptorTest). The success image must be a real
 *   bitmap: CatalogImage's onSuccess calls toBitmap() on it, and a
 *   zero-intrinsic-size drawable (a bare ColorDrawable) throws
 *   "width and height must be > 0" there — real art always has a
 *   size, so the fake must too (round 2, run 46872978838).
 * - TMDb hosts are used because ArtUrlPolicy allows them without a
 *   configured server host, so the request is built and the fake
 *   loader is consulted; an example.test URL would be refused by the
 *   policy and fall back before any fetch runs. The display URL wraps
 *   TMDb hosts through wsrv, so the fake decodes the direct URL back
 *   before deciding.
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
     * The row's still and poster both carry an 8 s loading deadline
     * (EpisodeListRow passes loadingDeadlineMs = 8_000L): past it the
     * tile is marked failed even if the fetch never errored. The
     * fall-through tests assert the poster was requested before this
     * deadline, so they pin the ERROR path — a deadline-only pass
     * would fail the guard.
     */
    private val stillDeadlineMs = 8_000L

    /**
     * Short-circuits the poster to a success; everything else proceeds
     * to the engine, where [FailStillFactory] fails it. Records every
     * requested URL (wsrv-wrapped) so the test can prove which art the
     * row actually tried.
     */
    private class PosterSuccessInterceptor(
        private val poster: String,
        private val successImage: Image,
        private val failPosterToo: Boolean = false,
        val calls: MutableList<String> = mutableListOf(),
    ) : Interceptor {
        override suspend fun intercept(chain: Interceptor.Chain): ImageResult {
            val data = chain.request.data.toString()
            calls += data
            val direct = PosterUrlPolicy.directUrlOfWsrv(data) ?: data
            return if (direct == poster && !failPosterToo) {
                SuccessResult(successImage, chain.request, DataSource.NETWORK)
            } else {
                chain.proceed()
            }
        }
    }

    /**
     * The still fails here, at the fetcher level — a fetch that throws
     * is a terminal failure for that attempt, and the engine turns it
     * into the error the tile's onError observes. (Pass-5's
     * FailingFetcherFactory, same shape.) An interceptor returning
     * ErrorResult instead never reaches onError under these
     * conditions: round 3 showed the chain stalling after the first
     * call with the hook at 0. The factory only ever sees the still:
     * the poster is short-circuited by the interceptor above, so it
     * throws for whatever reaches it. [calls] records every
     * consultation, so a stall can be localised to the engine (factory
     * never consulted) or to delivery (consulted, no retry) — see the
     * probe test below.
     */
    private class FailStillFactory(
        val calls: MutableList<Any> = mutableListOf(),
    ) : Fetcher.Factory<Any> {
        override fun create(data: Any, options: Options, imageLoader: ImageLoader): Fetcher? {
            calls += data
            return Fetcher { throw IOException("art dead") }
        }
    }

    private fun fakeLoader(
        failPosterToo: Boolean = false,
    ): Triple<ImageLoader, PosterSuccessInterceptor, FailStillFactory> {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val bitmap = Bitmap.createBitmap(1, 1, Bitmap.Config.ARGB_8888)
        val image = BitmapDrawable(context.resources, bitmap).asImage()
        val interceptor = PosterSuccessInterceptor(posterUrl, image, failPosterToo)
        val factory = FailStillFactory()
        val loader = ImageLoader.Builder(context)
            .components { add(interceptor); add(factory) }
            .build()
        return Triple(loader, interceptor, factory)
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

    // The error slot lives inside SubcomposeAsyncImage with cleared
    // semantics until a bitmap loads: read it from the unmerged tree,
    // or a merged-tree query misses it while it is showing.
    private fun retryNodeCount(): Int =
        compose.onAllNodesWithContentDescription(
            "Retry loading image",
            useUnmergedTree = true,
        ).fetchSemanticsNodes().size

    private fun fallbackLabelCount(): Int =
        compose.onAllNodesWithText("E92", useUnmergedTree = true)
            .fetchSemanticsNodes().size

    /**
     * Runs the queued initial composition, then advances the virtual
     * clock in bounded 500 ms steps until [condition] holds or the
     * bound is spent. Each step runs the frames that let an onError
     * bump recompose and re-issue the next attempt — and then yields
     * the test thread for a bounded real moment, because the fetch
     * itself runs on Coil's dispatcher (real threads, not the test
     * clock): round 5 proved 40 virtual steps elapse in ~100 ms of
     * real time, and the background thread never gets scheduled
     * inside that window, so the error is never delivered and the
     * chain stalls after the first call. The deadline test's probe
     * states the same rule ("give it a bounded moment to reach the
     * factory — a bare waitForIdle only settles composition"). The
     * virtual clock is still what drives the composition; the sleep
     * only lets the background dispatcher run between frames.
     */
    private fun driveUntil(maxSteps: Int = 40, condition: () -> Boolean): Boolean {
        compose.mainClock.advanceTimeBy(0)
        Thread.sleep(50)
        for (step in 1..maxSteps) {
            if (condition()) return true
            compose.mainClock.advanceTimeBy(500)
            Thread.sleep(50)
        }
        return condition()
    }

    private fun driveSteps(steps: Int) {
        repeat(steps) {
            compose.mainClock.advanceTimeBy(500)
            Thread.sleep(50)
        }
    }

    @Test
    fun deadStillFallsThroughToPoster() {
        compose.mainClock.autoAdvance = false
        val startMs = compose.mainClock.currentTime
        val (loader, interceptor, factory) = fakeLoader()
        compose.setContent {
            RaddStreamTheme {
                EpisodeListRow(
                    episode = episode(stillUrl),
                    isWatched = false,
                    isNext = true,
                    onPlay = {},
                    onDownload = {},
                    posterUrl = posterUrl,
                    imageLoader = loader,
                    forceLoad = true,
                )
            }
        }
        // The still fails (its two immediate auto-retries are spent at
        // once), the row falls through to the poster: the poster URL is
        // requested — and before the 8 s loading deadline, so this is
        // the error path firing the hook, not the deadline.
        val posterRequested = driveUntil {
            interceptor.calls.any { directOf(it) == posterUrl }
        }
        Assert.assertTrue(
            "poster never requested; interceptorCalls=${interceptor.calls} factoryCalls=${factory.calls}",
            posterRequested,
        )
        Assert.assertTrue(
            "poster requested only after the deadline " +
                "(virtual elapsed ${compose.mainClock.currentTime - startMs} ms)",
            compose.mainClock.currentTime - startMs < stillDeadlineMs,
        )
        // A few more frames let the poster's success paint. The
        // poster's fetch settles at once (the fake answers
        // immediately), so if the poster had failed instead its error
        // slot — retry button and "E92" label — would be showing now.
        driveSteps(5)
        Assert.assertEquals(
            "retry button still showing after the poster loaded",
            0,
            retryNodeCount(),
        )
        Assert.assertEquals(
            "fallback label still showing after the poster loaded",
            0,
            fallbackLabelCount(),
        )
    }

    @Test
    fun deadStillAndDeadPosterShowsPosterErrorSlot() {
        compose.mainClock.autoAdvance = false
        val startMs = compose.mainClock.currentTime
        val (loader, interceptor, factory) = fakeLoader(failPosterToo = true)
        compose.setContent {
            RaddStreamTheme {
                EpisodeListRow(
                    episode = episode(stillUrl),
                    isWatched = false,
                    isNext = true,
                    onPlay = {},
                    onDownload = {},
                    posterUrl = posterUrl,
                    imageLoader = loader,
                    forceLoad = true,
                )
            }
        }
        // Both fail: the row still falls through to the poster (it is
        // requested — the fall-through happens before the poster is
        // known dead), and ends on the poster's error slot, not a blank
        // tile and not a loop. The poster request is awaited FIRST:
        // the still's own error slot also carries a retry button, so
        // a retry seen before the switch would pin the wrong slot.
        val posterRequested = driveUntil {
            interceptor.calls.any { directOf(it) == posterUrl }
        }
        Assert.assertTrue(
            "poster never requested; interceptorCalls=${interceptor.calls} factoryCalls=${factory.calls}",
            posterRequested,
        )
        Assert.assertTrue(
            "poster requested only after the deadline " +
                "(virtual elapsed ${compose.mainClock.currentTime - startMs} ms)",
            compose.mainClock.currentTime - startMs < stillDeadlineMs,
        )
        val errorSlotShowing = driveUntil { retryNodeCount() == 1 }
        Assert.assertTrue(
            "poster error slot never showed; interceptorCalls=${interceptor.calls} factoryCalls=${factory.calls}",
            errorSlotShowing,
        )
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
        val (loader, interceptor, factory) = fakeLoader()
        var reports = 0
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(
                    url = stillUrl,
                    contentDescription = "Still",
                    fallbackLabel = "E92",
                    imageLoader = loader,
                    allowAnyHost = true,
                    forceLoad = true,
                    onLoadFailed = { reports++ },
                )
            }
        }
        // The immediate retries are spent at once, so the hook fires.
        val hookFired = driveUntil { reports == 1 }
        Assert.assertTrue("hook never fired; interceptorCalls=${interceptor.calls} factoryCalls=${factory.calls}", hookFired)
        Assert.assertEquals("hook should fire once on definitive failure", 1, reports)
        // Past the 20 s delayed retry the fetch goes out again and
        // fails again — the hook must not report the same URL twice.
        // The 30 s loading deadline cannot fire inside this window:
        // the delayed retry's own deadline restarts with its request.
        compose.mainClock.advanceTimeBy(21_000)
        val retried = driveUntil(20) { interceptor.calls.size >= 4 }
        Assert.assertTrue(
            "delayed retry never re-fetched; interceptorCalls=${interceptor.calls} factoryCalls=${factory.calls}",
            retried,
        )
        Assert.assertEquals(
            "hook fired again after the delayed retry; calls=${interceptor.calls}",
            1,
            reports,
        )
    }

    /**
     * PROBE (Dec 2026, round 4 diagnosis): rounds 1–4 all stalled
     * after the first fetch — one interceptor call, hook 0, the
     * fall-through reaching the poster only via the 8 s deadline.
     * Round 5 localised the stall past the engine: the factory IS
     * consulted (once, for the still) — so the fetch runs and the
     * error is produced, but it is never delivered to the
     * composable's onError. This probe is the factory-only control
     * (the pass-5 shape, NO interceptor) and now pins delivery too:
     * if the error slot shows here but not in the interceptor+factory
     * tests, the interceptor blocks delivery; if it shows nowhere,
     * the background dispatcher is starved of real time (see
     * [driveUntil]). The snapshot rides in the message either way.
     */
    @Test
    fun probeThrowingFactoryIsConsulted() {
        compose.mainClock.autoAdvance = false
        val context = ApplicationProvider.getApplicationContext<Context>()
        val factory = FailStillFactory()
        val loader = ImageLoader.Builder(context)
            .components { add(factory) }
            .build()
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(
                    url = stillUrl,
                    contentDescription = "Still",
                    fallbackLabel = "E92",
                    imageLoader = loader,
                    allowAnyHost = true,
                    forceLoad = true,
                )
            }
        }
        // The fetch runs on Coil's dispatcher, not the composition
        // clock, so drive frames for it to reach the factory — a bare
        // waitForIdle only settles composition.
        val consulted = driveUntil(40) { factory.calls.isNotEmpty() }
        val errorSlotShowing = driveUntil(40) { retryNodeCount() == 1 }
        val retryNodes = retryNodeCount()
        val labelNodes = fallbackLabelCount()
        Assert.assertTrue(
            "PROBE factoryCalls=${factory.calls} " +
                "retryNodes=$retryNodes labelNodes=$labelNodes",
            consulted && errorSlotShowing,
        )
        Assert.assertEquals(
            "probe error slot should show the E92 fallback label",
            1,
            labelNodes,
        )
    }
}
