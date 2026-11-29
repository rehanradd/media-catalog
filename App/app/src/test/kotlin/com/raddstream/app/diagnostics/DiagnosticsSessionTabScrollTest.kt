package com.raddstream.app.diagnostics

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.unit.dp
import com.raddstream.app.diagnostics.debug.DiagnosticsContent
import com.raddstream.app.diagnostics.debug.DiagnosticsSessionInfo
import com.raddstream.app.diagnostics.debug.DiagnosticsViewModel
import com.raddstream.app.ui.theme.RaddStreamTheme
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Chunk 2.1 (2026-11-29): the Diagnostics Session tab was a plain Column
 * inside a plain Column — no scroll anywhere — so on a phone the rows below
 * the fold (post health, and the Export / Copy / Clear buttons at the
 * bottom) were unreachable: the build-2354 Revyl retest tried wheel scroll,
 * anchored scroll, drag and program swipes and found no export control at
 * all. The fix makes the Session tab a LazyColumn inside a weight(1f) tab
 * area, so every row and button scrolls into reach like the
 * Timeline/Problems tabs.
 *
 * These tests render [DiagnosticsContent] in a phone-sized box
 * (360×640dp) with a long Session tab, switch to the Session tab, and
 * bring the bottom buttons into view with `performScrollTo` — the repo's
 * established idiom for a node below the fold (SearchFilterSheetTest,
 * DetailQualitySelectorTest, DashboardPaywallTest). On the old code there
 * is no scrollable container, so `performScrollTo` cannot bring the node
 * into view and `assertIsDisplayed` fails; on the fixed code it scrolls
 * into view and the taps fire the callbacks. (Round 1 tried swipe
 * gestures instead; under Robolectric the swipes moved nothing — the
 * nodes were found but stayed off-screen — so the tests use the
 * scroll-to mechanism the repo already proves.)
 *
 * The Timeline test pins the other half of the fix: a fillMaxSize child
 * of a Column is measured at the Column's full height and overflows the
 * bottom by the header, so the oldest events were unreachable even in a
 * scrolling list — the weight(1f) tab area gives every tab exactly the
 * space the header leaves.
 */
@RunWith(RobolectricTestRunner::class)
class DiagnosticsSessionTabScrollTest {

    @get:Rule
    val compose = createComposeRule()

    private fun sessionInfo(): DiagnosticsSessionInfo {
        val counters = (1..15).associate { "counter$it" to it.toLong() }
        val apiStats = (1..5).associate { i ->
            "GET /api/v1/endpoint$i" to ApiEndpointStats(
                endpoint = "GET /api/v1/endpoint$i",
                total = i.toLong(),
                ok = i.toLong(),
                maxDurationMs = i * 100L,
            )
        }
        val postHealth = mapOf(
            "123" to PostHealthStats(
                postId = "123",
                title = "The Penguin",
                total = 3L,
                deadEnds = 2L,
                railFailures = 1L,
                lastCause = "No working versions right now.",
            ),
            "456" to PostHealthStats(
                postId = "456",
                title = "Salaar",
                total = 1L,
                playbackFailures = 1L,
                lastCause = "Playback failed.",
            ),
        )
        return DiagnosticsSessionInfo(
            appVersion = "0.1.0",
            versionCode = 1,
            applicationId = "com.raddstream.app.debug",
            deviceModel = "Test Device",
            androidVersion = "Android 14 (SDK 34)",
            networkType = "wifi",
            serverHost = "radd-stream.ccwu.cc",
            sessionStartedMs = 1_700_000_000_000L,
            sessionId = "test-session-id",
            clockOffsetMs = 42L,
            counters = counters,
            remoteConfig = mapOf("downloads" to true, "ads" to false),
            apiStats = apiStats,
            postHealth = postHealth,
        )
    }

    private fun sampleEvent() = DiagnosticsEvent(
        id = 1L,
        timestampMs = 1_700_000_000_000L,
        type = DiagnosticsType.API,
        severity = DiagnosticsSeverity.INFO,
        summary = "GET /api/v1/posts → 200 in 90ms",
    )

    private fun showSessionTab(
        onExport: () -> Unit = {},
        onCopy: () -> Unit = {},
        onClearEvents: () -> Unit = {},
    ) {
        compose.setContent {
            RaddStreamTheme {
                Box(Modifier.size(360.dp, 640.dp)) {
                    DiagnosticsContent(
                        events = listOf(sampleEvent()),
                        uiState = DiagnosticsViewModel.UiState(sessionInfo = sessionInfo()),
                        onBackClick = {},
                        onQueryChange = {},
                        onToggleType = {},
                        onToggleSeverity = {},
                        onClearFilters = {},
                        onClearEvents = onClearEvents,
                        onExport = onExport,
                        onCopy = onCopy,
                        onCopyCrashTrace = {},
                    )
                }
            }
        }
        compose.onNodeWithText("Session").performClick()
    }

    @Test
    fun exportButtonIsReachableByScrollingAndFiresOnExport() {
        var exported = false
        showSessionTab(onExport = { exported = true })
        compose.onNodeWithText("Export diagnostics")
            .performScrollTo()
            .assertIsDisplayed()
            .performClick()
        assertTrue("scrolling to the Export button did not fire onExport", exported)
    }

    @Test
    fun copyButtonIsReachableByScrollingAndFiresOnCopy() {
        var copied = false
        showSessionTab(onCopy = { copied = true })
        compose.onNodeWithText("Copy diagnostics JSONL")
            .performScrollTo()
            .assertIsDisplayed()
            .performClick()
        assertTrue("scrolling to the Copy button did not fire onCopy", copied)
    }

    @Test
    fun clearButtonIsReachableByScrollingAndFiresOnClearEvents() {
        var cleared = false
        showSessionTab(onClearEvents = { cleared = true })
        compose.onNodeWithText("Clear events")
            .performScrollTo()
            .assertIsDisplayed()
            .performClick()
        assertTrue("scrolling to the Clear button did not fire onClearEvents", cleared)
    }

    @Test
    fun postHealthRowIsReachableByScrolling() {
        showSessionTab()
        // The post-health rows sit between the endpoint stats and the
        // buttons — reachable only if the tab scrolls.
        compose.onNodeWithText("The Penguin").performScrollTo().assertIsDisplayed()
    }

    @Test
    fun timelineOldestEventIsReachableByScrolling() {
        val events = (1..25).map { i ->
            DiagnosticsEvent(
                id = i.toLong(),
                timestampMs = 1_700_000_000_000L + i * 1_000L,
                type = DiagnosticsType.API,
                severity = DiagnosticsSeverity.INFO,
                summary = "event $i",
            )
        }
        compose.setContent {
            RaddStreamTheme {
                Box(Modifier.size(360.dp, 640.dp)) {
                    DiagnosticsContent(
                        events = events,
                        uiState = DiagnosticsViewModel.UiState(sessionInfo = sessionInfo()),
                        onBackClick = {},
                        onQueryChange = {},
                        onToggleType = {},
                        onToggleSeverity = {},
                        onClearFilters = {},
                        onClearEvents = {},
                        onExport = {},
                        onCopy = {},
                        onCopyCrashTrace = {},
                    )
                }
            }
        }
        // The Timeline shows newest first, so the oldest event is the
        // last item — reachable only if the tab area fits the remaining
        // height instead of overflowing it.
        compose.onNodeWithText("event 1").performScrollTo().assertIsDisplayed()
        // And scrolling back up returns to the newest event.
        compose.onNodeWithText("event 25").performScrollTo().assertIsDisplayed()
    }
}
