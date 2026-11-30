package com.raddstream.app.ui.components

import android.content.Context
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.test.core.app.ApplicationProvider
import coil3.ImageLoader
import coil3.intercept.Interceptor
import coil3.request.ImageResult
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
 * slot instead. This pins that with a loader whose interceptor stalls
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

    /** An interceptor that never answers — the request stays loading forever. */
    private class StallForeverInterceptor : Interceptor {
        override suspend fun intercept(chain: Interceptor.Chain): ImageResult {
            awaitCancellation()
        }
    }

    @Test
    fun stalledPosterDegradesToFallbackPastTheDeadline() {
        compose.mainClock.autoAdvance = false
        val context = ApplicationProvider.getApplicationContext<Context>()
        val stallingLoader = ImageLoader.Builder(context)
            .components { add(StallForeverInterceptor()) }
            .build()
        compose.setContent {
            RaddStreamTheme {
                // Coil 3 removed the LocalImageLoader CompositionLocal,
                // so the stalling loader is handed to the tile directly
                // (CatalogImage's imageLoader seam, null in production).
                CatalogImage(
                    url = "https://example.test/poster.jpg",
                    contentDescription = "Stalled poster",
                    fallbackLabel = "MC",
                    imageLoader = stallingLoader,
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
