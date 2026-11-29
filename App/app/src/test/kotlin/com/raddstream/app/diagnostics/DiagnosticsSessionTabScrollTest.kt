package com.raddstream.app.diagnostics

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performScrollToIndex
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
 * (360×640dp) with a long Session tab and scroll the tab's LazyColumn to
 * the item that holds each below-the-fold target, then assert the target
 * is displayed and (for the buttons) that tapping it fires the callback.
 *
 * Why `performScrollToIndex`, not swipes or `performScrollTo` (the two
 * round-1/round-2 attempts, both failed on the same 5 tests):
 * - Round 1 used swipeUp gestures: under Robolectric the swipes moved
 *   the list only a little — the nodes were composed but stayed
 *   off-screen, so `assertIsDisplayed` failed.
 * - Round 2 used `performScrollTo` on the target node: it failed with
 *   "could not find any node" — a LazyColumn only composes the items in
 *   or near its viewport, so a below-the-fold node does not exist in the
 *   semantics tree at all until the list is scrolled to it.
 * `performScrollToIndex` is the mechanism built for exactly this: it
 * scrolls the lazy list to the given item, composing it, after which the
 * node is found and displayed. The indices below are derived from the
 * test data and the production item order (see the comments at each
 * site); if the production order changes, the index math must follow.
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

    /**
     * Session-tab item indices for [sessionInfo], in production order:
     * 10 fixed rows (App, Application ID, Device, Android, Network,
     * Server, Session ID, Session started, Server clock offset, Events),
     * then 6 [DiagnosticsType] rows, 15 counter rows, 5 endpoint rows,
     * 2 post-health rows ("The Penguin" first — most failures first —
     * then "Salaar"), 1 remote-config toggle (collapsed, so its entries
     * are not items), then Export, Copy, Clear.
     */
    private val penguinIndex = 10 + DiagnosticsType.entries.size + 15 + 5
    private val exportIndex = penguinIndex + 2 + 1
    private val copyIndex = exportIndex + 1
    private val clearIndex = copyIndex + 1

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

    private fun scrollSessionTo(index: Int) {
        compose.onNodeWithTag("diagnosticsSessionList").performScrollToIndex(index)
    }

    @Test
    fun exportButtonIsReachableByScrollingAndFiresOnExport() {
        var exported = false
        showSessionTab(onExport = { exported = true })
        scrollSessionTo(exportIndex)
        compose.onNodeWithText("Export diagnostics")
            .assertIsDisplayed()
            .performClick()
        assertTrue("scrolling to the Export button did not fire onExport", exported)
    }

    @Test
    fun copyButtonIsReachableByScrollingAndFiresOnCopy() {
        var copied = false
        showSessionTab(onCopy = { copied = true })
        scrollSessionTo(copyIndex)
        compose.onNodeWithText("Copy diagnostics JSONL")
            .assertIsDisplayed()
            .performClick()
        assertTrue("scrolling to the Copy button did not fire onCopy", copied)
    }

    @Test
    fun clearButtonIsReachableByScrollingAndFiresOnClearEvents() {
        var cleared = false
        showSessionTab(onClearEvents = { cleared = true })
        scrollSessionTo(clearIndex)
        compose.onNodeWithText("Clear events")
            .assertIsDisplayed()
            .performClick()
        assertTrue("scrolling to the Clear button did not fire onClearEvents", cleared)
    }

    @Test
    fun postHealthRowIsReachableByScrolling() {
        showSessionTab()
        // The post-health rows sit between the endpoint stats and the
        // buttons — reachable only if the tab scrolls.
        scrollSessionTo(penguinIndex)
        compose.onNodeWithText("The Penguin").assertIsDisplayed()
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
        // The Timeline shows newest first (DiagnosticsContent reverses
        // the list), so "event 1" — the oldest — is the LAST item
        // (index 24) and "event 25" — the newest — is the FIRST (index
        // 0). Scrolling to the last item and back pins that the tab area
        // fits the remaining height instead of overflowing it.
        //
        // Two steps per target, and both are needed: performScrollToIndex
        // composes the item (a LazyColumn only composes items near its
        // viewport, so the node does not exist until the list is scrolled
        // to it — round 2 proved performScrollTo alone cannot find it),
        // then performScrollTo brings the composed node fully into view
        // (round 4: after the index scroll alone the last item was
        // composed but still not displayed). A phone user does the same
        // thing in one flick; the test splits it because the harness
        // cannot find an uncomposed node to flick at.
        compose.onNodeWithTag("diagnosticsEventList").performScrollToIndex(24)
        compose.onNodeWithText("event 1").performScrollTo().assertIsDisplayed()
        compose.onNodeWithTag("diagnosticsEventList").performScrollToIndex(0)
        compose.onNodeWithText("event 25").performScrollTo().assertIsDisplayed()
    }
}
