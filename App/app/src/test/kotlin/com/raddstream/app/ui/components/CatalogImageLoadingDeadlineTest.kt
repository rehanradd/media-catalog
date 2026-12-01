package com.raddstream.app.ui.components

import android.content.Context
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.test.core.app.ApplicationProvider
import coil3.ImageLoader
import coil3.fetch.Fetcher
import coil3.intercept.Interceptor
import coil3.request.ImageResult
import coil3.request.Options
import com.raddstream.app.images.ImageSizingPolicy
import com.raddstream.app.ui.theme.RaddStreamTheme
import kotlinx.coroutines.awaitCancellation
import org.junit.Assert
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Screenshot pass 2, issue 6 (30 Nov 2026): the Search "For you" posters
 * shimmered for 1+ min while the server struggled (facets 503,
 * search_timeout in the same pass) — a fetch that neither succeeds nor
 * fails never reaches the bounded retries, so the tile never degrades.
 * Past [IMAGE_LOADING_DEADLINE_MS] the loading slot paints the error
 * slot instead. This pins that with a loader whose fetcher stalls
 * forever (a fetch that never settles, the pass's shape): before the
 * deadline the tile is still loading (no fallback text), past it the
 * fallback is showing. The clock is frozen (the
 * SkeletonPlaceholderTest pattern) and advanced by hand, so the 30 s
 * delay fires on demand; the stalled fetch runs on Coil's dispatcher,
 * not the composition clock, so the composition still idles and the
 * queries run. Runs on the JVM under Robolectric because this project
 * has no emulator image.
 *
 * Requires an x86_64 runner. Robolectric's native runtime has no
 * Linux/aarch64 build (robolectric/robolectric#9166) and it fails while
 * the runner boots, so the exclusion for ARM hosts lives in
 * app/build.gradle.kts rather than here.
 */
@RunWith(RobolectricTestRunner::class)
class CatalogImageLoadingDeadlineTest {

    @get:Rule
    val compose = createComposeRule()

    /**
     * A fetcher that never answers — the request stays loading forever.
     *
     * The stall is at the fetcher level, the level where the load
     * actually executes. The first version of this test stalled with an
     * interceptor instead, and CI run 46338696609 showed the fallback
     * already painted before the deadline: with no real network under
     * Robolectric the fetch errors at once (see
     * CatalogImageLoadingTest), and the interceptor never gets a
     * request to stall. The fetcher is consulted for every request the
     * loader executes, so a fetcher that never returns is the stall
     * that holds. [Fetcher] is a fun interface whose single method is
     * the fetch, so the factory hands Coil a lambda that never returns.
     */
    private class StallForeverFetcherFactory : Fetcher.Factory<Any> {
        override fun create(data: Any, options: Options, imageLoader: ImageLoader): Fetcher? =
            Fetcher { awaitCancellation() }
    }

    /**
     * PROBE (30 Nov 2026, run 46347896483 diagnosis): the stalling
     * factory is never consulted — the tile reaches the fallback before
     * the first assertion, i.e. the fetch errors at once and the 2
     * immediate auto-retries are spent. Coil 3.4.0's own source
     * (RealImageLoader: the user's registry is the base, service-loader
     * and platform components are appended after it; EngineInterceptor
     * consults fetcher factories in order, first non-null win) says a
     * user Factory<Any> is consulted FIRST for any data — so if a fetch
     * runs at all, this factory is called. The probe records, in order,
     * whether the chain runs at all (interceptor), whether the factory
     * is consulted (factory), and which slot is actually showing: the
     * error slot carries the corner retry ("Retry loading image"), the
     * null-request early return in CatalogImage paints the fallback
     * card with NO retry. The assertion message carries the whole
     * snapshot, so the CI log establishes the mechanism in one run —
     * no more stall variants blind. This test stays as the guard: once
     * the factory IS consulted it pins the stall premise itself.
     *
     * ROUND 5 (30 Nov 2026, run 46362217384 attempt 2): the same
     * signature again — interceptorCalls=[] factoryCalls=[] mcNodes=1
     * retryNodes=0 — so the request is never built, not merely
     * stalled: MC with NO retry is the null-request early return, and
     * with allowAnyHost the only gate that can null it is the metered
     * gate (shouldLoad). The run-3 diagnosis ruled request==null OUT
     * by reading the code as "seed sizing, unmetered" — which assumes
     * the Hilt holder is null under Robolectric. The probe now records
     * the gate's own inputs (holder present? metered? sizing?
     * shouldLoad?) the same way CatalogImage reads them, so the CI log
     * settles whether that assumption holds. The tile is also forced
     * past the gate (forceLoad) so the probe pins the stall premise
     * whatever the environment reports; the gate itself is pinned by
     * ImageSizingPolicyTest. The factory call is awaited (bounded)
     * because the fetch runs on Coil's dispatcher, not the composition
     * clock — a bare waitForIdle only settles composition.
     */
    private class RecordingInterceptor : Interceptor {
        val calls = mutableListOf<String>()
        override suspend fun intercept(chain: Interceptor.Chain): ImageResult {
            calls += "data=${chain.request.data}"
            return chain.proceed()
        }
    }

    private class RecordingStallFactory : Fetcher.Factory<Any> {
        val calls = mutableListOf<Any>()
        override fun create(data: Any, options: Options, imageLoader: ImageLoader): Fetcher? {
            calls += data
            return Fetcher { awaitCancellation() }
        }
    }

    @Test
    fun stallingFactoryIsConsultedBeforeTheDeadline() {
        compose.mainClock.autoAdvance = false
        val context = ApplicationProvider.getApplicationContext<Context>()
        val interceptor = RecordingInterceptor()
        val factory = RecordingStallFactory()
        val probeLoader = ImageLoader.Builder(context)
            .components { add(interceptor); add(factory) }
            .build()
        // Round 5: the load gate's own inputs, read the same way
        // CatalogImage reads them — a null holder is the seed
        // (unmetered, permission off); a live holder reports the
        // environment's own metered verdict.
        val holder = imageSizingHolderOrNull(context)
        val metered = holder?.isMetered()
        val sizing = holder?.sizing?.value
        val shouldLoad = sizing?.let {
            ImageSizingPolicy.shouldLoad(it.imagesAllowedOnMobileData, metered ?: false)
        }
        val gate =
            "holder=${holder != null} metered=$metered sizing=$sizing shouldLoad=$shouldLoad"
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(
                    url = "https://example.test/poster.jpg",
                    contentDescription = "Stalled poster",
                    fallbackLabel = "MC",
                    imageLoader = probeLoader,
                    allowAnyHost = true,
                    forceLoad = true,
                )
            }
        }
        compose.waitForIdle()
        // The fetch runs on Coil's dispatcher, not the composition
        // clock, so give it a bounded moment to reach the factory —
        // a bare waitForIdle only settles composition. The 30 s
        // deadline cannot fire inside a 5 s wait.
        runCatching { compose.waitUntil(5_000) { factory.calls.isNotEmpty() } }
        val mcNodes = compose.onAllNodes(hasText("MC")).fetchSemanticsNodes().size
        val retryNodes = compose.onAllNodesWithContentDescription("Retry loading image")
            .fetchSemanticsNodes().size
        Assert.assertTrue(
            "PROBE $gate interceptorCalls=${interceptor.calls} " +
                "factoryCalls=${factory.calls} mcNodes=$mcNodes retryNodes=$retryNodes",
            factory.calls.isNotEmpty(),
        )
    }

    @Test
    fun stalledPosterDegradesToFallbackPastTheDeadline() {
        compose.mainClock.autoAdvance = false
        val context = ApplicationProvider.getApplicationContext<Context>()
        val stallingLoader = ImageLoader.Builder(context)
            .components { add(StallForeverFetcherFactory()) }
            .build()
        compose.setContent {
            RaddStreamTheme {
                // Coil 3 removed the LocalImageLoader CompositionLocal,
                // so the stalling loader is handed to the tile directly
                // (CatalogImage's imageLoader seam, null in production).
                // allowAnyHost: example.test is a fake host, and once
                // the configured server URL resolves ArtUrlPolicy
                // refuses it — without this the tile falls back before
                // any fetch runs, and the test would pin the policy,
                // not the deadline. The stall below is what is pinned.
                CatalogImage(
                    url = "https://example.test/poster.jpg",
                    contentDescription = "Stalled poster",
                    fallbackLabel = "MC",
                    imageLoader = stallingLoader,
                    allowAnyHost = true,
                    forceLoad = true,
                )
            }
        }
        // Still loading: the shimmer shows, no fallback text yet. The
        // query reads the unmerged tree: past the deadline the fallback
        // paints from the error slot inside SubcomposeAsyncImage, whose
        // semantics are cleared until a bitmap loads (the run-7
        // ShimmerBox pattern) — the node exists but is unmerged, so a
        // merged-tree query would miss it and the assertion would lie.
        compose.onNode(hasText("MC"), useUnmergedTree = true).assertDoesNotExist()
        // Past the deadline the tile degrades to the fallback instead of
        // shimmering on — the same branded card the error slot paints.
        compose.mainClock.advanceTimeBy(IMAGE_LOADING_DEADLINE_MS + 1)
        compose.onNode(hasText("MC"), useUnmergedTree = true).assertExists()
    }

    @Test
    fun loadFailedHookFiresOncePastTheDeadline() {
        // Screenshot pass 5 (1 Dec 2026): the Detail hero falls through
        // its backdrop list on definitive failure — the hook is what
        // advances it. A stalled fetch fires it once past the deadline,
        // and only once: the error path and the deadline path share the
        // failure, and one failure must advance one backdrop, not two.
        compose.mainClock.autoAdvance = false
        val context = ApplicationProvider.getApplicationContext<Context>()
        val stallingLoader = ImageLoader.Builder(context)
            .components { add(StallForeverFetcherFactory()) }
            .build()
        var failedCalls = 0
        compose.setContent {
            RaddStreamTheme {
                CatalogImage(
                    url = "https://example.test/poster.jpg",
                    contentDescription = "Stalled poster",
                    fallbackLabel = "MC",
                    imageLoader = stallingLoader,
                    allowAnyHost = true,
                    forceLoad = true,
                    onLoadFailed = { failedCalls++ },
                )
            }
        }
        // Before the deadline nothing has failed yet.
        compose.mainClock.advanceTimeBy(IMAGE_LOADING_DEADLINE_MS - 1)
        compose.waitForIdle()
        Assert.assertEquals(0, failedCalls)
        // Past the deadline the hook fires once.
        compose.mainClock.advanceTimeBy(2)
        compose.waitForIdle()
        Assert.assertEquals(1, failedCalls)
    }
}
