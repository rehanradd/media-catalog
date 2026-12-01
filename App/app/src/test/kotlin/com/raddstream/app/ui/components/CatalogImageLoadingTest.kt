package com.raddstream.app.ui.components

import android.content.Context
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.test.core.app.ApplicationProvider
import coil3.ImageLoader
import coil3.fetch.Fetcher
import coil3.request.Options
import com.raddstream.app.ui.theme.RaddStreamTheme
import java.io.IOException
import org.junit.Assert
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Robo run 8: a poster that had not loaded yet was scored as a picture —
 * the McLintock! detail poster measured 1.63:1, and the sampled colours are
 * the poster's own surfaceVariant box and outlineVariant frame, no artwork at
 * all. Until a request produces a bitmap the box holds the loading shimmer,
 * not an image, so the image node stays out of the accessibility tree until
 * there is an image to describe (the run-7 ShimmerBox pattern); on success
 * it appears with its content description, and on error the fallback card
 * speaks instead. Pins that a loading poster exposes no image node.
 *
 * Runs on the JVM under Robolectric because this project has no emulator image.
 * The clock is frozen (the SkeletonPlaceholderTest pattern) so the shimmer's
 * infinite transition never advances past the first frame. Under Robolectric
 * the request cannot fetch — there is no real network — so by the time the
 * first query runs (onNode waits for idle) the load has already errored and
 * the fallback card is showing. That is still a "no bitmap yet" state, and it
 * is the state the test pins: the old code carried the content description
 * from the first frame in every state, so it would expose the image node here
 * too and fail the first assertion. The transient loading state itself is not
 * observable from a Robolectric test — every node query waits for idle first.
 *
 * Requires an x86_64 runner. Robolectric's native runtime has no Linux/aarch64
 * build (robolectric/robolectric#9166) and it fails while the runner boots, so
 * the exclusion for ARM hosts lives in app/build.gradle.kts rather than here.
 */
@RunWith(RobolectricTestRunner::class)
class CatalogImageLoadingTest {

    @get:Rule
    val compose = createComposeRule()

    @Test
    fun loadingPosterHasNoImageNode() {
        compose.mainClock.autoAdvance = false
        compose.setContent {
            RaddStreamTheme {
                // Prod-leak audit S4 (2026-11-20): the URL is deliberately
                // unresolvable — the test only needs a URL string, and a real
                // TMDB address made the test depend on "no real network under
                // Robolectric". example.test never resolves, so the load
                // errors the same way on any runner.
                CatalogImage(
                    url = "https://example.test/poster.jpg",
                    contentDescription = "McLintock! poster",
                    fallbackLabel = "MC",
                )
            }
        }
        // No image node until the request produces a bitmap: on the old code
        // the SubcomposeAsyncImage carried "McLintock! poster" from the first
        // frame, so the checker scored the loading shimmer as a picture — and
        // it would carry it in the error state too, which is the state this
        // test observes under Robolectric.
        // onNode is a rule member and assertDoesNotExist is a member of the
        // returned interaction (the Session 131 trap — neither is imported);
        // hasContentDescription is a top-level matcher.
        compose.onNode(hasContentDescription("McLintock! poster")).assertDoesNotExist()
        // And the fallback card speaks instead of the blank rectangle: the
        // load errored (no real network under Robolectric), onError left
        // loaded false, so the error slot paints the branded card with the
        // initials — the checker scores a labelled fallback, not a bare box.
        // assertExists is likewise a member, not an import.
        compose.onNode(hasText("MC")).assertExists()
    }

    /**
     * A fetcher that fails at once — the error path's deterministic
     * counterpart to CatalogImageLoadingDeadlineTest's stalling
     * fetcher. A fetch that throws is a terminal failure for that
     * attempt, so the bounded auto-retries are spent in milliseconds
     * instead of on the real network's schedule.
     */
    private class FailingFetcherFactory : Fetcher.Factory<Any> {
        override fun create(data: Any, options: Options, imageLoader: ImageLoader): Fetcher? =
            Fetcher { throw IOException("test fetch failure") }
    }

    @Test
    fun loadFailedHookFiresOnceOnError() {
        // Screenshot pass 5 (1 Dec 2026): the Detail hero falls through
        // its backdrop list on definitive failure — the hook is what
        // advances it. The bounded auto-retries are spent and the hook
        // fires once. allowAnyHost + forceLoad force a real fetch attempt
        // (without them the tile can fall back before any fetch runs, and
        // the hook — correctly — never fires on a request never made).
        //
        // CI run 46571632053 diagnosis (this test as first written):
        // the fetch went to the real network (example.test DNS
        // failure, three sequential attempts) inside a waitUntil(5 s)
        // — and waitUntil can never settle that chain here at all.
        // AndroidX's AndroidComposeTestRule.waitUntil advances the main
        // clock by a frame ONLY when autoAdvance is true; this test
        // freezes the clock (the shimmer's infinite transition), so no
        // frame ever runs during the wait, no recomposition ever
        // re-issues the next attempt after onError bumps `attempt`,
        // and the terminal branch — the hook — never runs. The fetch
        // itself is Coil-dispatcher work, so the wait is a bounded
        // wall-clock loop that runs one frame per iteration — a frame
        // is what lets the attempt bump recompose and re-issue the
        // next attempt — and sleeps between frames so Coil's
        // dispatcher can error; the failing fetcher makes each
        // attempt settle at once instead of on DNS timing. The first
        // version of this loop pumped waitForIdle() instead of
        // advancing the clock — CI run 46574004710 failed it the same
        // way (hook calls=0): with a frozen clock waitForIdle does
        // not produce a frame either, so the chain still stalled
        // after the first error. The sibling loading test never proved
        // the chain settles: its fallback shows after the FIRST
        // error, no retry needed.
        compose.mainClock.autoAdvance = false
        val context = ApplicationProvider.getApplicationContext<Context>()
        val failingLoader = ImageLoader.Builder(context)
            .components { add(FailingFetcherFactory()) }
            .build()
        val startMs = compose.mainClock.currentTime
        var failedCalls = 0
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(
                    url = "https://example.test/poster.jpg",
                    contentDescription = "Dead poster",
                    fallbackLabel = "MC",
                    imageLoader = failingLoader,
                    allowAnyHost = true,
                    forceLoad = true,
                    onLoadFailed = { failedCalls++ },
                )
            }
        }
        val deadlineMs = System.currentTimeMillis() + 10_000
        while (failedCalls == 0 && System.currentTimeMillis() < deadlineMs) {
            compose.mainClock.advanceTimeByFrame()
            Thread.sleep(10)
        }
        Assert.assertEquals("hook calls=$failedCalls", 1, failedCalls)
        // The hook must have fired on the error path, not on the
        // loading deadline: the deadline is 30 s of virtual time, and
        // the loop above advances one frame (16 ms) per iteration and
        // exits as soon as the hook fires — a few iterations for a
        // failing fetcher, nowhere near 30 s.
        Assert.assertTrue(
            "hook fired past the deadline (virtual elapsed " +
                "${compose.mainClock.currentTime - startMs} ms)",
            compose.mainClock.currentTime - startMs < IMAGE_LOADING_DEADLINE_MS,
        )
    }
}
