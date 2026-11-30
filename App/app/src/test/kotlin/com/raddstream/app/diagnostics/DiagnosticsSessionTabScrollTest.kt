package com.raddstream.app.diagnostics

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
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
import org.robolectric.annotation.Config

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
 * The Timeline test uses index scrolling, and that is deliberate —
 * it is the lesson of CI rounds 2–9 on this branch, all failing the same
 * single test while the 4 Session tests passed on the identical
 * Box(weight 1f) + LazyColumn container with performScrollToIndex:
 * - Round 1 used swipeUp gestures: the nodes were composed but stayed
 *   off-screen after 10–12 swipes — the swipes moved the list only part
 *   of the way.
 * - Round 2 used `performScrollTo` on the target node: it failed with
 *   "could not find any node" — a LazyColumn only composes the items in
 *   or near its viewport, so a below-the-fold node does not exist in the
 *   semantics tree at all until the list is scrolled to it.
 * - Round 3 used `performScrollToIndex` with the order backwards
 *   ("event 25" asserted after scrolling to index 24, which holds the
 *   oldest event) — the test's own bug, not the harness's.
 * - Round 4 fixed the order and still failed ("event 1" composed but
 *   not displayed after the index scroll); round 5 added
 *   `performScrollTo` after the index scroll and the node was not even
 *   found. The index scroll lands differently run to run for this list
 *   in the Robolectric harness (round 4: composed but not displayed;
 *   round 5: not composed at all) — but rounds 4–5 never settled the
 *   layout before asserting (no waitForIdle, and the Robolectric window
 *   was never the 360×640 the test renders in), so neither round
 *   separates a harness-settle failure from a real one.
 * - Round 6 flicked like a user instead — and died at the FIRST
 *   assertion, before any flick: "event 25" composed but not displayed.
 *   The flicks were never the problem; the first layout pass had not
 *   settled.
 * - Round 7 pinned order by immediate existence; round 8 showed the
 *   newest event is not in the semantics tree at all immediately after
 *   setContent ("could not find any node").
 * - Round 9 added `waitUntil` (10s) for "event 25" to compose — and the
 *   wait itself timed out (ComposeTimeoutException at the waitUntil
 *   call, run 46256869886). waitUntil is the wrong primitive here: this
 *   repo already proved it in ScrollingChipRowTest, whose fling test is
 *   @Ignore'd because waitUntil times out at 10s of virtual time under
 *   Robolectric three runs running — the fling it waits on never
 *   settles in this harness, and neither did the first layout pass.
 *   The flicks depend on that same unsettled fling decay, so they go
 *   with it.
 *
 * Round 10 (2026-11-30) therefore drives the test through the
 * mechanisms this harness has PROVEN: `waitForIdle()` after setContent
 * (the documented settle — it waits for pending draw and layout
 * passes, and ScreenSnapshotTest / ScrollingChipRowTest / HomeHeaderTest
 * all use it green) and `performScrollToIndex` on the Timeline list —
 * the exact mechanism the 4 Session tests use on the identical
 * container. Two more alignments, both precedented: the test carries
 * `@Config(qualifiers = "w360dp-h640dp")` so the Robolectric window is
 * the 360×640 phone the Box renders (PlayerReviewFixesTest does the
 * same for bounds assertions — without it, isDisplayed measures
 * against a window that is not the phone under test), and a
 * `waitForIdle()` follows every scroll before the assertion, so no
 * assert reads a layout that has not landed. The assertions are
 * unchanged in strength — newest displayed with no scroll, oldest
 * displayed after scrolling to the last item, newest displayed again
 * after scrolling back — and the zero-padded labels stay, so every
 * label matches exactly one row. The display property for a
 * scrolled-to last item is independently proven by the 4 Session tests
 * on the identical Box(weight 1f) + LazyColumn container.
 *
 * Round 10 (2026-11-30) ran and falsified the wait half: Android
 * 46330360553 FAILED on the same test, same line, same message as
 * round 6 — `onNodeWithText("event 25").assertIsDisplayed()`,
 * "is not displayed", 1.6s in. waitForIdle changed nothing, because
 * the framework is already idle after setContent; the items are
 * composed but their placement has not run, and no clock advance runs
 * it. (Backend 46330232828 SUCCESS — the rebase fixed the
 * test_ci_manifest failure, as expected.) Round 11 therefore keeps
 * waitForIdle + @Config and ADDS the missing piece: a real scroll
 * interaction before the first assert (to index 1, then back to 0),
 * the same layout-invalidating interaction every passing assert in
 * this class already goes through. No assertion changes; nothing is
 * weakened.
 *
 * Round 11 ran and falsified the scroll half too: Android 46331759884
 * ended FAILURE (not cancelled — the earlier "cancelled / hang flake"
 * reading was wrong; job "assembleDebug + testDebugUnitTest" failed,
 * lintDebug passed), same test, same line 367, same message, 3411
 * tests with 1 failed, 1 skipped. The scroll-to-1-and-back drive
 * changed nothing: the scrolls run without error yet the first assert
 * still finds the node composed but not displayed. Round 12 therefore
 * changes the harness, not the assertions: (a) the rule migrates to
 * the v2 createComposeRule (androidx.compose.ui.test.junit4.v2) the
 * job log itself flags as the replacement — StandardTestDispatcher
 * instead of UnconfinedTestDispatcher — and (b) the test clicks away
 * to the Session tab and back to Timeline before asserting, the one
 * interaction type no Timeline round has tried before the first assert
 * and the exact sequence every passing assert in this class already
 * goes through (tab click, then scroll). No assertion changes;
 * nothing is weakened.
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
 * display asserts after flicks. (Superseded in round 10: the test
 * asserts display again, after waitForIdle settles the layout — see
 * above.)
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
 * to let a fling settle) and only then asserts existence. Round 9 ran
 * and falsified that premise too: the wait itself timed out
 * (ComposeTimeoutException at the waitUntil call, run 46256869886) —
 * see the Round 10 note above. The flick logic is gone in round 10;
 * the zero-padded labels stay, and no assertion is weakened.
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
    @Config(qualifiers = "w360dp-h640dp")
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
        // SETTLE (round 10): the first layout pass has not run yet
        // immediately after setContent in this harness (round 6 died on
        // the first assertion with the node composed but not displayed;
        // round 8 with it not composed at all). waitForIdle waits for
        // the pending draw and layout passes; waitUntil (round 9) does
        // not settle this and times out instead.
        //
        // DRIVE (round 12): round 11 proved the scroll drive alone
        // changes nothing — same failure, same line 367, because a
        // scroll only moves LazyListState; it never forced the first
        // layout pass that places the items. What every passing assert
        // in this class actually goes through first is a TAB CLICK:
        // the Session tests click a tab (a real state change, 0 -> 2),
        // then scroll. The Timeline test never clicked anything before
        // its first assert — Timeline is the default tab. So this round
        // clicks away to Session and back to Timeline ("Timeline"
        // substring-matches the "Timeline (25)" tab label) before the
        // round-11 scroll drive, each click followed by waitForIdle.
        // The rule itself is also v2 now (see the class KDoc).
        compose.waitForIdle()
        compose.onNodeWithText("Session").performClick()
        compose.waitForIdle()
        compose.onNodeWithText("Timeline").performClick()
        compose.waitForIdle()
        compose.onNodeWithTag("diagnosticsEventList").performScrollToIndex(1)
        compose.waitForIdle()
        compose.onNodeWithTag("diagnosticsEventList").performScrollToIndex(0)
        compose.waitForIdle()
        // ORDER, explicit: the Timeline renders newest first
        // (DiagnosticsContent reverses the list), so the NEWEST event is
        // the first item and is on screen with no scrolling. Below-fold
        // items are not composed at all (round 2), so the newest event
        // being displayed pins it at index 0.
        compose.onNodeWithText("event 25").assertIsDisplayed()
        // REACHABILITY: the OLDEST event is the last item (index 24).
        // performScrollToIndex is the mechanism the 4 Session tests use
        // on the identical container — it composes the item and brings
        // it into view. A waitForIdle follows the scroll so the assert
        // reads the landed layout, not the pre-scroll one.
        compose.onNodeWithTag("diagnosticsEventList").performScrollToIndex(events.lastIndex)
        compose.waitForIdle()
        compose.onNodeWithText("event 01").assertIsDisplayed()
        // And scrolling back returns to the newest event — the list
        // scrolls both ways.
        compose.onNodeWithTag("diagnosticsEventList").performScrollToIndex(0)
        compose.waitForIdle()
        compose.onNodeWithText("event 25").assertIsDisplayed()
    }
}
