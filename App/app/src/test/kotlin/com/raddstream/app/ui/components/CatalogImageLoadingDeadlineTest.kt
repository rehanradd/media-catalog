package com.raddstream.app.ui.components

import android.content.Context
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.test.core.app.ApplicationProvider
import coil3.ImageLoader
import coil3.fetch.Fetcher
import coil3.request.Options
import com.raddstream.app.ui.theme.RaddStreamTheme
import kotlinx.coroutines.awaitCancellation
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
                )
            }
        }
        // Still loading: the shimmer shows, no fallback text yet.
        compose.onNode(hasText("MC")).assertDoesNotExist()
        // Past the deadline the tile degrades to the fallback instead of
        // shimmering on — the same branded card the error slot paints.
        compose.mainClock.advanceTimeBy(IMAGE_LOADING_DEADLINE_MS + 1)
        compose.onNode(hasText("MC")).assertExists()
    }
}
