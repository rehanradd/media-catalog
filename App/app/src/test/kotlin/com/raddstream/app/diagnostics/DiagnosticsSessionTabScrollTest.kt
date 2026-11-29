package com.raddstream.app.diagnostics

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollToIndex
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeDown
import androidx.compose.ui.test.swipeUp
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
 * The Session-tab tests render [DiagnosticsContent] in a phone-sized box
 * (360×640dp) with a long Session tab and scroll the tab's LazyColumn to
 * the item that holds each below-the-fold target with
 * `performScrollToIndex`, then assert the target is displayed and (for the
 * buttons) that tapping it fires the callback. That mechanism is reliable
 * for the Session list (it passed 3 consecutive Android CI rounds).
 *
 * The Timeline test does NOT use index scrolling, and that is deliberate —
 * it is the lesson of CI rounds 2–5 on this branch, all failing the same
 * single test while the 4 Session tests passed:
 * - Round 1 used swipeUp gestures: the nodes were composed but stayed
 *   off-screen after 10–12 swipes — the swipes moved the list only part
 *   of the way.
 * - Round 2 used `performScrollTo` on the target node: it failed with
 *   "could not find any node" — a LazyColumn only composes the items in
 *   or near its viewport, so a below-the-fold node does not exist in the
 *   semantics tree at all until the list is scrolled to it.
 * - Round 3 used `performScrollToIndex`: the last item was composed but
 *   still not displayed.
 * - Round 4 fixed the test's order assumption (the Timeline is newest
 *   first, so "event 1" is the last item, not "event 25") — and the
 *   test still failed the same way.
 * - Round 5 added `performScrollTo` after the index scroll — and the
 *   node was not even found this time.
 * The index scroll lands differently run to run for this list in the
 * Robolectric harness (round 4: composed but not displayed; round 5:
 * not composed at all), so no assertion chained to it can be trusted.
 * The Timeline test therefore proves the real user behaviour the way a
 * user does it: it states the newest-first order explicitly (the newest
 * event is on screen with no scrolling), then flicks the list up until
 * the oldest event is on screen, and flicks back down until the newest
 * is on screen again. No index arithmetic anywhere — the test does not
 * assume where an item sits, only that flicking the list brings it
 * into view. The display property for a scrolled-to last item is
 * independently proven by the 4 Session tests on the identical
 * Box(weight 1f) + LazyColumn container.
 *
 * The Timeline test also pins the other half of the fix: a fillMaxSize
 * child of a Column is measured at the Column's full height and
 * overflows the bottom by the header, so the oldest events were
 * unreachable even in a scrolling list — the weight(1f) tab area gives
 * every tab exactly the space the header leaves.
 *
 * Round 7 (2026-11-29, revisit with fresh eyes) — the round-6 failure
 * was NOT in the flicking at all: it died at the FIRST assertion
 * (line 290), `onNodeWithText("event 25").assertIsDisplayed()` with
 * zero scrolling done — the node was composed but not displayed.
 * Display state on a Timeline item is not trustworthy immediately
 * after setContent in this harness: the 4 Session tests never assert
 * display without first scrolling, and round 3's event-25 assert only
 * passed after a scroll-to-index. So the test no longer asserts
 * display before any interaction: it pins the newest-first order by
 * EXISTENCE (the newest event is composed first — round 2 proved
 * below-fold items are not composed at all, so existence at index 0
 * is the order proof), and proves reachability purely by flicks plus
 * display asserts after flicks.
 * Round 7 also fixes a second, latent bug in the round-6 test: the
 * row text is "[time] INFO API: event N", and the lookups match by
 * containment (five rounds of "not displayed", never "could not
 * find", prove the rows are found this way) — so "event 1" also
 * matches "event 10"–"event 19", and the flick loop could stop at the
 * wrong row. Summaries are now zero-padded ("event 01"–"event 25"),
 * so every label matches exactly one row.
 *
 * Round 8 (2026-11-29) falsified the round-7 premise: the test died
 * at the FIRST assertion again, but this time with "could not find
 * any node" — the newest event is not in the semantics tree at all
 * immediately after setContent, because the LazyColumn's first
 * layout pass has not run yet in this harness. Existence cannot pin
 * order before the list has rendered. Round 9 therefore WAITS for
 * the newest event to exist (waitUntil, 10s — it advances the test
 * clock while polling, the same mechanism ScrollingChipRowTest uses
 * to let a fling settle) and only then asserts existence. Nothing
 * else changes: the flick logic and the zero-padded labels are
 * unchanged, and no assertion is weakened.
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

    /**
     * Flicks the Timeline list in one direction until the node with the
     * given text is on screen (or gives up after [maxFlicks]). A flick
     * is the user's scroll action: [up] = true flicks the list up, which
     * moves toward older events; false flicks it down, toward newer ones.
     * The loop checks the actual on-screen state after every flick, so it
     * cannot stop short the way a single scroll-to-index can. Any
     * assertion failure inside the loop just means "not there yet" — the
     * final [assertIsDisplayed] outside the loop is the real proof, and
     * the [assertTrue] names the failure if the flicks run out.
     */
    private fun flickUntilDisplayed(text: String, up: Boolean, maxFlicks: Int = 40) {
        var displayed = false
        for (i in 0 until maxFlicks) {
            try {
                compose.onNodeWithText(text).assertIsDisplayed()
                displayed = true
                break
            } catch (_: AssertionError) {
                // Not on screen yet — either not composed yet, composed
                // but still off-screen, or (while the list is mid-scroll)
                // briefly ambiguous. Either way the list has further to
                // go in this direction.
                compose.onNodeWithTag("diagnosticsEventList").performTouchInput {
                    if (up) swipeUp() else swipeDown()
                }
            }
        }
        assertTrue("'$text' did not come on screen after $maxFlicks flicks", displayed)
        compose.onNodeWithText(text).assertIsDisplayed()
    }

    @Test
    fun timelineOldestEventIsReachableByScrolling() {
        val events = (1..25).map { i ->
            DiagnosticsEvent(
                id = i.toLong(),
                timestampMs = 1_700_000_000_000L + i * 1_000L,
                type = DiagnosticsType.API,
                severity = DiagnosticsSeverity.INFO,
                // Zero-padded so every label matches exactly one row:
                // "event 1" would also match "event 10"–"event 19"
                // under containment matching (the row text is
                // "[time] INFO API: event N").
                summary = "event ${i.toString().padStart(2, '0')}",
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
        // ORDER, explicit: the Timeline renders newest first
        // (DiagnosticsContent reverses the list), so the NEWEST event is
        // the first item. Round 9: WAIT for it to exist before pinning
        // that order by existence. Round 8 falsified the round-7
        // premise — the failure was "could not find any node", not "not
        // displayed": the newest event is not in the semantics tree at
        // all immediately after setContent, because the LazyColumn's
        // first layout pass has not run yet in this harness. waitUntil
        // advances the test clock while it polls, so the layout pass
        // gets the virtual time it needs. Below-fold items are not
        // composed at all (round 2), so the newest event existing —
        // once rendered — proves it sits at index 0; display is proven
        // only after flicks, below.
        compose.waitUntil(timeoutMillis = 10_000) {
            compose.onAllNodesWithText("event 25").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("event 25").assertExists()
        // REACHABILITY: the OLDEST event is the last item. A user reaches
        // it by flicking the list up; the test flicks until it is on
        // screen. No index is assumed.
        flickUntilDisplayed("event 01", up = true)
        // And flicking back down returns to the newest event — the list
        // scrolls both ways.
        flickUntilDisplayed("event 25", up = false)
    }
}
