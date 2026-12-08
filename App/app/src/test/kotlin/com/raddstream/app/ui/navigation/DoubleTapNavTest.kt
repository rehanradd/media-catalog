package com.raddstream.app.ui.navigation

import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Speed audit P0-1 (Dec 2026): a double-tap stacked the same screen
 * twice, so Back landed on the same screen again and looked broken.
 *
 * The audit found navigateToPost() and the Browse / Search / Settings /
 * Live TV navigates with no launchSingleTop — while the direct-URL
 * Player navigate and Embed already had it (Session 114). The fix is
 * file-wide now: every tap navigate in NavGraph.kt carries
 * launchSingleTop, so a second tap on the same destination is a no-op
 * at the controller level instead of a second copy on the stack. The
 * only exception is the two onboarding navigates (Setup → next,
 * Region → Home), whose popUpTo(inclusive = true) already leaves the
 * source off the stack, so there is nothing to stack.
 *
 * PosterCard adds the second layer: a 500 ms tap debounce on the tile
 * itself, so the duplicate navigation work never even starts.
 *
 * Drift tests over the source in the `NavTabHomeTest` pattern: the
 * graph needs Hilt screens to compose, so the wiring is pinned here.
 */
class DoubleTapNavTest {

    private fun repoFile(relativePath: String): File {
        var dir: File? = File("").absoluteFile
        while (dir != null) {
            if (File(dir, "brand.properties").isFile) {
                return File(dir, relativePath)
            }
            dir = dir.parentFile
        }
        error("brand.properties not found above ${File("").absolutePath}")
    }

    private val navGraph: File by lazy {
        repoFile("App/app/src/main/kotlin/com/raddstream/app/ui/navigation/NavGraph.kt")
    }

    private val source: String by lazy {
        assertTrue("NavGraph.kt is missing at ${navGraph.path}", navGraph.isFile)
        navGraph.readText()
    }

    private val posterCard: File by lazy {
        repoFile("App/app/src/main/kotlin/com/raddstream/app/ui/components/PosterCard.kt")
    }

    private val posterSource: String by lazy {
        assertTrue("PosterCard.kt is missing at ${posterCard.path}", posterCard.isFile)
        posterCard.readText()
    }

    @Test
    fun `every navigate in the graph is single-top or pops its source inclusively`() {
        // One segment per navigate call: from the call to the next call
        // (or the end of the file). A segment must carry launchSingleTop,
        // or pop its source off the stack inclusively (the two onboarding
        // navigates — Setup and Region leave for good, so there is
        // nothing to stack). A segment with neither is a double-tap
        // stacking bug waiting to happen.
        val marker = "navController.navigate("
        val starts = mutableListOf<Int>()
        var at = source.indexOf(marker)
        while (at >= 0) {
            starts.add(at)
            at = source.indexOf(marker, at + marker.length)
        }
        assertTrue("NavGraph.kt no longer navigates anywhere", starts.isNotEmpty())
        starts.forEachIndexed { index, start ->
            val end = if (index + 1 < starts.size) starts[index + 1] else source.length
            val segment = source.substring(start, end)
            assertTrue(
                "A navigate at offset $start must carry launchSingleTop = true " +
                    "or popUpTo(inclusive = true) — a double-tap on it stacks " +
                    "a second copy and Back looks broken (speed audit P0-1): " +
                    segment.take(160).replace("\n", " "),
                segment.contains("launchSingleTop = true") ||
                    segment.contains("inclusive = true"),
            )
        }
    }

    @Test
    fun `navigateToPost is single-top`() {
        val start = source.indexOf("private fun NavHostController.navigateToPost")
        assertTrue("navigateToPost is gone from NavGraph.kt", start >= 0)
        val end = source.indexOf("@OptIn", start)
        assertTrue("navigateToPost body not found", end > start)
        val body = source.substring(start, end)
        assertTrue(
            "navigateToPost must navigate with launchSingleTop = true — " +
                "a double-tap on a poster stacks two identical Detail " +
                "screens (Session 157, speed audit P0-1)",
            body.contains("launchSingleTop = true"),
        )
    }

    @Test
    fun `live tv play channel is single-top`() {
        // The audit's :476 — Live TV → Player had no builder at all.
        val start = source.indexOf("onPlayChannel = { streamId, title ->")
        assertTrue("Live TV onPlayChannel is gone from NavGraph.kt", start >= 0)
        val segment = source.substring(start, start + 600)
        assertTrue(
            "Live TV's play-channel navigate must carry launchSingleTop = true — " +
                "a double-tap on a channel stacks two identical players",
            segment.contains("launchSingleTop = true"),
        )
    }

    @Test
    fun `poster card debounces the tile tap`() {
        assertTrue(
            "PosterCard must define a tap-debounce window (speed audit P0-1)",
            posterSource.contains("POSTER_TAP_DEBOUNCE_MS"),
        )
        assertTrue(
            "PosterCard must gate the repeat tap on elapsed time, not on " +
                "recomposition",
            posterSource.contains("SystemClock.uptimeMillis()"),
        )
        assertTrue(
            "PosterCard's combinedClickable must fire the debounced tap, " +
                "not the raw onClick",
            posterSource.contains("onClick = debouncedOnClick"),
        )
        assertTrue(
            "The first tile tap must always fire: the last-tap stamp " +
                "starts as null, never 0 — Robolectric freezes " +
                "SystemClock at 0, so a 0L start swallows the first tap " +
                "in unit tests (CI run 48080822975, 6 failures)",
            posterSource.contains("mutableStateOf<Long?>(null)"),
        )
    }
}
