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
        // V3 (run 47029531110, 3 Dec 2026 — the FIFTH failure) went
        // back to the v1 rule and the DeadlineTest probe's exact
        // pattern (waitForIdle, then waitUntil on a Coil-side
        // signal), and recorded TWO signals — and this time the
        // failure localised itself: "hook calls (factory=1 errors=1
        // hook=0 virtualElapsed=1344 ms)". The fetch STARTED (the
        // factory was consulted once) and ERRORED (the interceptor
        // recorded one ErrorResult), but the error never reached
        // onError: no retry was ever issued (factory stayed 1) and
        // the hook never fired. Coil 3.4.0's own source says why the
        // delivery is the fragile step: AsyncImagePainter launches
        // the request with launchWithDeferredDispatch, whose
        // resumption after the fetch is Unconfined — so updateState
        // and CatalogImage's onError run on COIL'S thread, and the
        // retry depends on a snapshot-state write from that
        // background thread (attempt++) becoming a recomposition on
        // the composition's frame clock. Every attempt so far froze
        // that clock (autoAdvance = false, the shimmer's infinite
        // transition) and drove it by hand — and no test in this
        // codebase has EVER observed a Coil fetch result delivered
        // to a composable under Robolectric. V4 is the one clock
        // regime never tried: let the clock RUN (autoAdvance = true)
        // and wait for the state to settle, instead of freezing it
        // and pumping it. The error path completes in milliseconds
        // once the frame clock runs, far inside the 30 s deadline
        // the guard pins — and if the deadline fires first instead,
        // the guard still fails the test, so a pass still proves
        // the error path, not the deadline path.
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
        // V4: the clock RUNS. autoAdvance = true from the start, so
        // the frame clock advances in real time and the recomposition
        // that a background-thread snapshot write schedules actually
        // executes — the frozen clock is the one thing all five
        // failures shared. No waitForIdle (the shimmer's infinite
        // transition never idles) and no hand-pumped loop: a single
        // bounded waitUntil on the settled STATE (failedCount == 1).
        // The error path completes in milliseconds once frames run,
        // far inside the 30 s deadline; if the deadline fires first
        // instead, waitUntil returns at ~30 s and the guard below
        // still fails the test — so a pass proves the error path,
        // not the deadline path.
        compose.mainClock.autoAdvance = true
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
        // One bounded wait on the settled state: the three fetch
        // failures spend the retries and fire the hook once, and the
        // running frame clock turns each background-thread onError
        // into the recomposition that issues the next attempt.
        // waitUntil polls and returns the moment the condition holds;
        // it is not a wall-clock wait. The 30 s bound is the
        // deadline itself: if the chain never settles, the deadline
        // fires the hook instead at ~30 s, and the guard below fails
        // the test for firing on the wrong path.
        runCatching { compose.waitUntil(30_000) { failedCount == 1 } }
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
        // the error path settles in milliseconds once frames run —
        // a hook at ~30 s is the deadline firing instead, and this
        // guard fails it.
        Assert.assertTrue(
            "hook fired past the deadline ($diagnosis)",
            compose.mainClock.currentTime - startMs < IMAGE_LOADING_DEADLINE_MS,
        )
    }
}
