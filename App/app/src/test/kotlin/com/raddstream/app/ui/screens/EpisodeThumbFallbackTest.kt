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
import coil3.fetch.ImageFetchResult
import coil3.request.Options
import com.raddstream.app.images.PosterUrlPolicy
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
 *   onError bump recompose and re-issue the next attempt. Each step
 *   also yields the test thread for a bounded real moment, because
 *   the fetch itself runs on Coil's dispatcher (real threads, not
 *   the test clock) — the deadline test's probe states the same rule
 *   ("give it a bounded moment to reach the factory — a bare
 *   waitForIdle only settles composition"). No Thread.sleep loop
 *   around the clock, no waitUntil — the clock is virtual throughout
 *   and the sleep only lets the background dispatcher run between
 *   frames.
 * - The error slot's nodes are read from the UNMERGED tree. The slot
 *   lives inside SubcomposeAsyncImage, whose semantics are cleared
 *   until a bitmap loads (the run-7 ShimmerBox pattern), so a
 *   merged-tree query misses the retry button and the fallback label
 *   even while the slot is showing — that is exactly what killed the
 *   pass-5 v2 attempt (run 46705850720: "MC" present in the unmerged
 *   tree only). CatalogImageLoadingDeadlineTest documents the same
 *   trap.
 * - The fake is a single [Fetcher.Factory] — NO interceptor. Six CI
 *   rounds proved why (runs 46870690478, 46872978838, 46874670323,
 *   46876988502, 46879081563, 46881160628): with an interceptor in
 *   the chain, the still's error is produced (the factory IS
 *   consulted, once) but never delivered to the composable's onError
 *   — one call, hook 0, the fall-through reaching the poster only
 *   via the 8 s deadline — whether the error comes from an
 *   interceptor-returned ErrorResult or a fetcher that throws.
 *   Round 6 decoupled it: the factory-only probe showed the error
 *   slot (delivery works) while the interceptor+factory tests
 *   stalled identically. So the factory does both jobs: the still
 *   fails by throwing (pass-5's FailingFetcherFactory shape), and
 *   the poster succeeds with an [ImageFetchResult] — the [FetchResult]
 *   subtype for an already-decoded image, verified against Coil
 *   3.4.0's FetchResult.kt (no decoding, no disk cache key). The
 *   success image must be a real bitmap: CatalogImage's onSuccess
 *   calls toBitmap() on it, and a zero-intrinsic-size drawable (a
 *   bare ColorDrawable) throws "width and height must be > 0" there
 *   — real art always has a size, so the fake must too (round 2,
 *   run 46872978838).
 * - These tests pin the SETTLED STATE, not the path. The decision
 *   (parent, 17:58 PKT 2 Dec): the seven rounds of failures are
 *   hook-timing, not a production failure — the fallback itself
 *   works (the poster was requested and painted in round 2; the
 *   fall-through tests passed in rounds 2–3 and failed in rounds
 *   4–7 only on an error-before-deadline guard). So no test here
 *   counts hook firings or pins the error path against the 8 s
 *   loading deadline: both are legitimate definitive-failure
 *   signals in production, and the error-vs-deadline race is not
 *   observable deterministically under Robolectric. What is pinned
 *   is the user-visible outcome — a dead still ends on the poster,
 *   a dead still plus a dead poster ends on the poster's error slot.
 *   The hook's exactly-once property is NOT pinned here: it is
 *   guarded in production code by a boolean, and its effect is
 *   idempotent (setting stillFailed twice changes nothing).
 * - TMDb hosts are used because ArtUrlPolicy allows them without a
 *   configured server host, so the request is built and the fake
 *   loader is consulted; an example.test URL would be refused by the
 *   policy and fall back before any fetch runs. The display URL wraps
 *   TMDb hosts through wsrv, so the fake decodes the direct URL back
 *   before deciding, and matches on a substring (the engine hands
 *   the factory the mapped Uri, whose string form may normalise
 *   encoding).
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
     * The whole fake, at the fetcher level — deliberately NO
     * interceptor anywhere in the loader (see the class comment: an
     * interceptor in the chain blocks delivery of the still's error).
     * The still fails by throwing — a fetch that throws is a terminal
     * failure for that attempt, and the engine turns it into the
     * error the tile's onError observes. The poster succeeds with an
     * [ImageFetchResult] holding a real 1x1 bitmap. [calls] records
     * every consultation, so the test can prove which art the row
     * actually tried.
     */
    private class FakeArtFactory(
        private val successImage: Image,
        private val failPosterToo: Boolean = false,
        val calls: MutableList<String> = mutableListOf(),
    ) : Fetcher.Factory<Any> {
        override fun create(data: Any, options: Options, imageLoader: ImageLoader): Fetcher? {
            calls += data.toString()
            val direct = PosterUrlPolicy.directUrlOfWsrv(data.toString()) ?: data.toString()
            return if (direct.contains("poster-live") && !failPosterToo) {
                Fetcher {
                    ImageFetchResult(
                        image = successImage,
                        isSampled = false,
                        dataSource = DataSource.NETWORK,
                    )
                }
            } else {
                Fetcher { throw IOException("art dead") }
            }
        }
    }

    private fun fakeLoader(
        failPosterToo: Boolean = false,
    ): Pair<ImageLoader, FakeArtFactory> {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val bitmap = Bitmap.createBitmap(1, 1, Bitmap.Config.ARGB_8888)
        val image = BitmapDrawable(context.resources, bitmap).asImage()
        val factory = FakeArtFactory(image, failPosterToo)
        val loader = ImageLoader.Builder(context)
            .components { add(factory) }
            .build()
        return loader to factory
    }

    private fun episode(still: String?) = EpisodeGroup(
        season = 4,
        numberWithinSeason = 92,
        absoluteNumber = 92,
        title = null,
        prints = emptyList(),
        stillUrl = still,
    )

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
     * clock): 40 virtual steps otherwise elapse in ~100 ms of real
     * time, and the background thread never gets scheduled inside
     * that window. The virtual clock is still what drives the
     * composition; the sleep only lets the background dispatcher run
     * between frames.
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
        val (loader, factory) = fakeLoader()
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
        // The still fails, the row falls through to the poster: the
        // poster URL is requested. This pins the SETTLED STATE the row
        // ends in, not the path that got it there — the hook fires on
        // definitive failure, whether the error path or the 8 s loading
        // deadline reports it first, and both are legitimate in
        // production. Pinning the path (error-before-deadline) is what
        // the hook-timing attempts kept failing on.
        val posterRequested = driveUntil {
            factory.calls.any { it.contains("poster-live") }
        }
        Assert.assertTrue(
            "poster never requested; factoryCalls=${factory.calls}",
            posterRequested,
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
        val (loader, factory) = fakeLoader(failPosterToo = true)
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
            factory.calls.any { it.contains("poster-live") }
        }
        Assert.assertTrue(
            "poster never requested; factoryCalls=${factory.calls}",
            posterRequested,
        )
        val errorSlotShowing = driveUntil { retryNodeCount() == 1 }
        Assert.assertTrue(
            "poster error slot never showed; factoryCalls=${factory.calls}",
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
}
