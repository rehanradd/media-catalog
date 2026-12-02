package com.raddstream.app.player

import androidx.media3.common.Player
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The start budget (research rule 4.1): under two seconds the picture is the narration, past
 * two the viewer deserves a hint, past eight something to press, past sixty the attempt
 * itself is the problem. These are the policy's own boundaries, proved here with a fake
 * clock — no player, no surface, no device.
 */
class StartDeadlineTest {

    @Test
    fun `a fresh start is silent`() {
        assertEquals(StartDeadlineStage.SILENT, StartDeadline.stage(0, firstFrame = false))
        assertEquals(StartDeadlineStage.SILENT, StartDeadline.stage(1_999, firstFrame = false))
    }

    @Test
    fun `two seconds earns the soft hint`() {
        assertEquals(StartDeadlineStage.HINT, StartDeadline.stage(2_000, firstFrame = false))
        assertEquals(StartDeadlineStage.HINT, StartDeadline.stage(7_999, firstFrame = false))
    }

    @Test
    fun `eight seconds earns the actions`() {
        assertEquals(StartDeadlineStage.ACTIONS, StartDeadline.stage(8_000, firstFrame = false))
        assertEquals(StartDeadlineStage.ACTIONS, StartDeadline.stage(59_999, firstFrame = false))
    }

    @Test
    fun `sixty seconds with no frame gives up`() {
        assertEquals(StartDeadlineStage.GIVE_UP, StartDeadline.stage(60_000, firstFrame = false))
        assertEquals(StartDeadlineStage.GIVE_UP, StartDeadline.stage(120_000, firstFrame = false))
    }

    @Test
    fun `a first frame disarms the deadline at any age`() {
        assertEquals(StartDeadlineStage.SILENT, StartDeadline.stage(60_000, firstFrame = true))
        assertEquals(StartDeadlineStage.SILENT, StartDeadline.stage(0, firstFrame = true))
    }

    @Test
    fun `only a ready player counts as a first frame`() {
        // Session 99: the ticker used to disarm on a known duration, and a
        // stalled copy knows its duration from the playlist or file header
        // while the picture is still black — the deadline never fired and
        // the player buffered forever. READY is the only state that proves
        // the pipeline can render; buffering, idle and ended do not.
        assertFalse(StartDeadline.hasFirstFrame(Player.STATE_IDLE))
        assertFalse(StartDeadline.hasFirstFrame(Player.STATE_BUFFERING))
        assertFalse(StartDeadline.hasFirstFrame(Player.STATE_ENDED))
        assertTrue(StartDeadline.hasFirstFrame(Player.STATE_READY))
    }

    @Test
    fun `the stage the screen shows follows the phase and the elapsed time`() {
        val starting = PlayerUiState(connected = true, startElapsedMs = 5_000)
        assertEquals(StartDeadlineStage.HINT, starting.startDeadlineStage)

        val acting = PlayerUiState(connected = true, startElapsedMs = 10_000)
        assertEquals(StartDeadlineStage.ACTIONS, acting.startDeadlineStage)

        val late = PlayerUiState(connected = true, startElapsedMs = 65_000)
        assertEquals(StartDeadlineStage.GIVE_UP, late.startDeadlineStage)

        val playing = PlayerUiState(connected = true, isPlaying = true, startElapsedMs = 65_000)
        assertEquals(StartDeadlineStage.SILENT, playing.startDeadlineStage)

        val givenUp = PlayerUiState(connected = true, deadlineGiveUp = true, startElapsedMs = 65_000)
        assertEquals(StartDeadlineStage.GIVE_UP, givenUp.startDeadlineStage)
    }

    @Test
    fun `try another print walks the ranks after the one being tried`() {
        val bundle = PlaybackBundle(
            renditions = listOf(
                PlaybackRendition(rank = 1, playback = PlaybackInfo(playUrl = "https://example.invalid/h1", streamId = "h1")),
                PlaybackRendition(rank = 2, playback = PlaybackInfo(playUrl = "https://example.invalid/h2", streamId = "h2")),
                PlaybackRendition(rank = 3, playback = PlaybackInfo(playUrl = "https://example.invalid/h3", streamId = "h3")),
            ),
        )
        val first = bundle.renditions[0]
        val state = PlayerUiState(bundle = bundle, activeRendition = first)
        assertEquals("h2", state.nextPrintHandle)
        assertTrue(state.canTryAnotherPrint)

        val last = PlayerUiState(bundle = bundle, activeRendition = bundle.renditions[2])
        assertNull("the last rank has nothing ahead of it", last.nextPrintHandle)
    }

    @Test
    fun `a single print falls back to its own runner-ups`() {
        val bundle = PlaybackBundle(
            renditions = listOf(
                PlaybackRendition(
                    rank = 1,
                    playback = PlaybackInfo(playUrl = "https://example.invalid/h1", streamId = "h1", backupStreamIds = listOf("b1", "b2")),
                ),
            ),
        )
        val state = PlayerUiState(bundle = bundle, activeRendition = bundle.renditions[0])
        assertEquals("b1", state.nextPrintHandle)
    }

    @Test
    fun `no other print anywhere means no try-another button`() {
        val bundle = PlaybackBundle(
            renditions = listOf(
                PlaybackRendition(rank = 1, playback = PlaybackInfo(playUrl = "https://example.invalid/h1", streamId = "h1")),
            ),
        )
        val state = PlayerUiState(bundle = bundle, activeRendition = bundle.renditions[0])
        assertNull(state.nextPrintHandle)
        assertEquals(false, state.canTryAnotherPrint)

        val empty = PlayerUiState()
        assertNull(empty.nextPrintHandle)
    }

    @Test
    fun `the stall watchdog fires before the sixty second give-up`() {
        // Screenshot pass 3 (30 Nov 2026): a cold /api/v1/stream resolve
        // took 47.16 s live, so the twenty-second watchdog fired on a load
        // that would have played. Fifty seconds is the automatic failover
        // now — a slow resolve survives it and a truly hung one still
        // fails over before the sixty-second card, the last resort.
        assertEquals(50_000L, StartDeadline.START_WATCHDOG_MS)
        assertTrue(StartDeadline.START_WATCHDOG_MS < StartDeadline.GIVE_UP_AFTER_MS)
        assertEquals(StartDeadlineStage.ACTIONS, StartDeadline.stage(StartDeadline.START_WATCHDOG_MS, firstFrame = false))
    }

    @Test
    fun `the print sheet timing reads as seconds with one decimal`() {
        assertEquals("1.4 s", StartDeadline.formatSeconds(1_400))
        assertEquals("0.0 s", StartDeadline.formatSeconds(0))
        assertEquals("30.0 s", StartDeadline.formatSeconds(30_000))
    }

    @Test
    fun `the notice elapsed line appears only past ten seconds`() {
        // P-3: a normal 2–3 s start never grows a counter; the line counts
        // from the request, so a 12 s wait reads "Trying HD 720p · 12s".
        assertNull(StartDeadline.formatWaitElapsed("HD 720p", 0))
        assertNull(StartDeadline.formatWaitElapsed("HD 720p", 9_999))
        assertNull(StartDeadline.formatWaitElapsed("HD 720p", -500))
        assertEquals("Trying HD 720p · 10s", StartDeadline.formatWaitElapsed("HD 720p", 10_000))
        assertEquals("Trying HD 720p · 12s", StartDeadline.formatWaitElapsed("HD 720p", 12_499))
        assertEquals("Trying HD 720p · 12s", StartDeadline.formatWaitElapsed("HD 720p", 12_999))
        assertEquals("Trying HD 720p · 20s", StartDeadline.formatWaitElapsed("HD 720p", 20_000))
        assertEquals("12s", StartDeadline.formatWaitElapsed(null, 12_000))
        assertEquals("12s", StartDeadline.formatWaitElapsed("  ", 12_000))
    }

    // ── per-rung stall (3 Dec 2026, Doraemon) ──────────────────────────

    @Test
    fun `the per-rung stall budget is ten seconds inside the fifty-second watchdog`() {
        assertEquals(10_000L, StartDeadline.PER_RUNG_STALL_MS)
        assertTrue(StartDeadline.PER_RUNG_STALL_MS < StartDeadline.START_WATCHDOG_MS)
        assertTrue(StartDeadline.PER_RUNG_STALL_MS > StartDeadline.ACTIONS_AFTER_MS)
    }

    @Test
    fun `a rung with no frame and nothing buffered is abandoned at ten seconds`() {
        assertTrue(StartDeadline.shouldAbandonRung(10_000, hasFirstFrame = false, bufferedMs = 0))
        assertTrue(StartDeadline.shouldAbandonRung(30_000, hasFirstFrame = false, bufferedMs = 0))
    }

    @Test
    fun `a rung is not abandoned before its ten seconds are up`() {
        assertFalse(StartDeadline.shouldAbandonRung(9_999, hasFirstFrame = false, bufferedMs = 0))
        assertFalse(StartDeadline.shouldAbandonRung(0, hasFirstFrame = false, bufferedMs = 0))
    }

    @Test
    fun `a first frame saves the rung at any age`() {
        assertFalse(StartDeadline.shouldAbandonRung(60_000, hasFirstFrame = true, bufferedMs = 0))
    }

    @Test
    fun `a rung that buffered anything is progressing, not stalled`() {
        // A slow-but-working load keeps the full fifty seconds — only a
        // rung that produced nothing is abandoned at ten.
        assertFalse(StartDeadline.shouldAbandonRung(10_000, hasFirstFrame = false, bufferedMs = 1))
        assertFalse(StartDeadline.shouldAbandonRung(30_000, hasFirstFrame = false, bufferedMs = 5_000))
    }
}
