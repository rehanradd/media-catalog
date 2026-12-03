package com.raddstream.app.ui.components

import android.content.Context
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.test.core.app.ApplicationProvider
import coil3.ImageLoader
import coil3.fetch.Fetcher
import coil3.intercept.Interceptor
import coil3.request.ErrorResult
import coil3.request.ImageResult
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
     * Records every fetch the loader executes, then fails it at once —
     * the error path's deterministic counterpart to
     * CatalogImageLoadingDeadlineTest's stalling fetcher. A fetch that
     * throws is a terminal failure for that attempt, so the bounded
     * auto-retries are spent in milliseconds instead of on the real
     * network's schedule. The call count is the "fetch started"
     * signal; the interceptor's error count is the "fetch errored"
     * signal — together they localise a stall to started / errored /
     * delivered instead of one bare hook count.
     */
    private class RecordingFailingFactory : Fetcher.Factory<Any> {
        val calls = mutableListOf<Any>()
        override fun create(data: Any, options: Options, imageLoader: ImageLoader): Fetcher? {
            calls += data
            return Fetcher { throw IOException("test fetch failure") }
        }
    }

    /**
     * Records each fetch result on Coil's dispatcher, so the test can
     * wait (in real time) for a fetch to FAIL before advancing the
     * virtual clock to run the queued error handling. The fetch runs
     * on Coil's dispatcher, not the composition clock — a bare
     * waitForIdle only settles composition (the
     * CatalogImageLoadingDeadlineTest probe pattern: it waits on a
     * Coil-side side effect, not on a Compose node). The interceptor
     * is the outermost layer, so `chain.proceed()` returns the
     * engine's ErrorResult for a failed fetch; a success would pass
     * through unrecorded, and this loader never succeeds.
     */
    private class RecordingErrorInterceptor : Interceptor {
        val errors = mutableListOf<ImageResult>()
        override suspend fun intercept(chain: Interceptor.Chain): ImageResult {
            val result = chain.proceed()
            if (result is ErrorResult) errors += result
            return result
        }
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
        // Why this version exists (CI run 46705850720, 1 Dec 2026 — the
        // third failure of this test, and the park): the previous version
        // drove the chain with a bare advanceTimeBy loop (40 steps of
        // 500 ms) and then asserted the fallback node. It failed at the
        // fallback assertion, not at the hook count — "MC" was never
        // found. Two test bugs, both in the harness, not in production:
        //
        // 1. TIMING. The loop advances virtual time, but the fetch
        // chain lives on Coil's dispatcher (real time): each attempt
        // needs a real-thread fetch round trip, then a clock advance
        // to run the queued onError + recomposition that issues the
        // next attempt. Forty advanceTimeBy calls execute in a few
        // milliseconds of real time — the three sequential fetch
        // round trips never complete inside the loop, so the chain
        // stalls before the first error even reaches the UI. The v1
        // and v2 timing-loop fixes failed identically (hook calls=0)
        // for the same structural reason: advancing the virtual clock
        // cannot make a real thread go faster. The fix is to
        // interleave the two clocks — waitUntil (bounded, real time)
        // on a Coil-side signal, then advanceTimeBy to run the queued
        // main work. waitUntil is the mechanism the DeadlineTest
        // probe already uses for exactly this ("give it a bounded
        // moment to reach the factory — a bare waitForIdle only
        // settles composition"), and it is not a wall-clock wait: it
        // polls a condition and returns the moment it holds.
        //
        // 2. SEMANTICS. The fallback assertion used the merged tree,
        // but the error slot lives inside SubcomposeAsyncImage, whose
        // semantics are cleared until a bitmap loads (the run-7
        // ShimmerBox pattern) — so even a settled chain is invisible
        // to a merged-tree query. The DeadlineTest's
        // stalledPosterDegradesToFallbackPastTheDeadline already
        // documents this: it queries the fallback with
        // useUnmergedTree = true. This test does the same.
        //
        // V2 (run 47027309050, 3 Dec 2026 — the FOURTH failure) kept
        // the state-based pin and the interceptor + waitUntil loop but
        // ran under the v2 compose rule, and failed at the failed=1
        // assertion: the suite ran 55.2 s, i.e. all twelve 5 s
        // waitUntil calls timed out, so the interceptor never
        // recorded an error — the fetch never completed on Coil's
        // side. The "MC" assertion passing proves nothing: the
        // loading slot paints the fallback card from the first frame,
        // before any fetch runs. Root suspect: the v2 rule itself —
        // this file was the ONLY v2 user in the whole test tree, and
        // its runTest wrapping never ran the painter's request
        // coroutine: advanceTimeBy(0) composed, but waitUntil's
        // real-time waits never pumped the test scheduler, so the
        // fetch never started. V3 goes back to the v1 rule and to the
        // DeadlineTest probe's exact pattern (waitForIdle, then
        // waitUntil on a Coil-side signal), which is the only pattern
        // in this codebase proven in CI to observe a Coil-side side
        // effect — and records TWO signals (factory calls + errors)
        // so a failure localises the layer it died on: 0 factory
        // calls = fetch never started; factory calls but 0 errors =
        // started, never errored; errors but hook 0 = errored, never
        // delivered to onError.
        //
        // STATE-BASED PIN (the Q19 lesson: hook-timing assertions are
        // unobservable under Robolectric — assert the resulting UI
        // state, not that a hook fired). The hook's firing is pinned
        // as rendered state, not as a counter read: the count is a
        // Compose State, and a Text outside CatalogImage (whose
        // semantics are cleared until a bitmap loads) renders it, so
        // a merged-tree query finds "failed=1" only when the hook
        // fired exactly once. The production hook behaviour was
        // verified correct in code; what this test pins is that the
        // error chain settles to the fallback with the hook fired
        // once — and the deadline guard below still proves it fired
        // on the error path, not on the loading deadline.
        compose.mainClock.autoAdvance = false
        val context = ApplicationProvider.getApplicationContext<Context>()
        val errorInterceptor = RecordingErrorInterceptor()
        val failingFactory = RecordingFailingFactory()
        val failingLoader = ImageLoader.Builder(context)
            .components { add(errorInterceptor); add(failingFactory) }
            .build()
        val startMs = compose.mainClock.currentTime
        var failedCount by mutableIntStateOf(0)
        compose.setContent {
            RaddStreamTheme {
                Column {
                    // The count text sits OUTSIDE CatalogImage, so the
                    // cleared-semantics subtree cannot hide it from a
                    // merged-tree query. It is a probe, not UI: the
                    // production tile never renders it.
                    Text("failed=$failedCount")
                    CatalogImage(
                        url = "https://example.test/poster.jpg",
                        contentDescription = "Dead poster",
                        fallbackLabel = "MC",
                        imageLoader = failingLoader,
                        allowAnyHost = true,
                        forceLoad = true,
                        onLoadFailed = { failedCount++ },
                    )
                }
            }
        }
        // Drive the chain explicitly, interleaving the two clocks the
        // way the DeadlineTest probe does: waitForIdle after setContent
        // runs the initial composition AND the painter's request
        // coroutine, so the first fetch is actually issued — a bare
        // advanceTimeBy(0) under the v2 rule composed without ever
        // starting it (run 47027309050: all twelve waitUntil calls
        // timed out, errors stayed 0). Each iteration then waits
        // (real time, bounded) for the next fetch failure to be
        // recorded on Coil's dispatcher, waits for idle to deliver
        // that error to onError on the main thread — the bump of
        // attempt and the recomposition that issues the following
        // attempt — and advances the virtual clock 100 ms. Three
        // failures spend the retries and fire the hook once. If a
        // resumption has not been posted yet when the clock advances,
        // the next iteration's waitUntil absorbs it (the wait returns
        // at once once the failure is recorded) — the loop
        // self-corrects instead of stalling. 12 iterations is 4x the
        // 3 failures the chain needs; virtual time advanced by the
        // loop itself is at most 1.2 s, far under the 30 s deadline
        // the guard below pins.
        compose.waitForIdle()
        var recordedErrors = 0
        for (step in 1..12) {
            if (failedCount == 1) break
            runCatching {
                compose.waitUntil(5_000) { errorInterceptor.errors.size > recordedErrors }
            }
            recordedErrors = errorInterceptor.errors.size
            compose.waitForIdle()
            compose.mainClock.advanceTimeBy(100)
        }
        // The diagnostic assert runs FIRST, so if the chain never
        // settled CI prints the layer it died on — factory calls
        // (fetch started?), errors (fetch errored?), hook, virtual
        // time — instead of a bare node-miss from assertExists,
        // which carries no message.
        val diagnosis =
            "factory=${failingFactory.calls.size} " +
                "errors=${errorInterceptor.errors.size} hook=$failedCount " +
                "virtualElapsed=${compose.mainClock.currentTime - startMs} ms"
        Assert.assertEquals("hook calls ($diagnosis)", 1, failedCount)
        // The fallback card is the settled state: the error slot
        // paints it once the retries are spent. Queried unmerged —
        // the slot is inside the cleared-semantics SubcomposeAsyncImage.
        compose.onNode(hasText("MC"), useUnmergedTree = true).assertExists()
        // The hook fired exactly once, pinned as rendered state: the
        // count text outside the tile reads "failed=1" only on exactly
        // one definitive failure — a double fire would read "failed=2".
        compose.onNode(hasText("failed=1")).assertExists()
        // The hook must have fired on the error path, not on the
        // loading deadline: the deadline is 30 s of virtual time, and
        // the loop above advances at most 1.2 s of it.
        Assert.assertTrue(
            "hook fired past the deadline ($diagnosis)",
            compose.mainClock.currentTime - startMs < IMAGE_LOADING_DEADLINE_MS,
        )
    }
}
