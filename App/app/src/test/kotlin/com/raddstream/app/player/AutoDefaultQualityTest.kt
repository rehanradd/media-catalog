package com.raddstream.app.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Automatic default quality (8 Dec 2026, owner direction 01:32 PKT): the app
 * picks the starting rung by itself — phone 720p, tablet 1080p, slow link
 * 480p — and steps down when playback stalls repeatedly, never up.
 */
class AutoDefaultQualityTest {

    // ── the default computation ──────────────────────────────────────────

    @Test
    fun `a phone starts at 720p`() {
        assertEquals("720p", AutoDefaultQuality.autoDefaultBand(isTablet = false, isSlowNetwork = false))
    }

    @Test
    fun `a tablet starts at 1080p`() {
        assertEquals("1080p", AutoDefaultQuality.autoDefaultBand(isTablet = true, isSlowNetwork = false))
    }

    @Test
    fun `a slow link starts at 480p on a phone`() {
        assertEquals("480p", AutoDefaultQuality.autoDefaultBand(isTablet = false, isSlowNetwork = true))
    }

    @Test
    fun `a slow link starts at 480p on a tablet too`() {
        // Slowness outranks the device class: a tablet that cannot feed
        // 1080p stalls there just like a phone stalls at 720p.
        assertEquals("480p", AutoDefaultQuality.autoDefaultBand(isTablet = true, isSlowNetwork = true))
    }

    @Test
    fun `the tablet cutoff is the sw600dp bucket`() {
        assertTrue(AutoDefaultQuality.isTablet(600))
        assertTrue(AutoDefaultQuality.isTablet(840))
        assertFalse(AutoDefaultQuality.isTablet(599))
        assertFalse(AutoDefaultQuality.isTablet(360))
    }

    @Test
    fun `slow means under 720p's nominal bitrate, unknown is not slow`() {
        assertTrue(AutoDefaultQuality.isSlowNetwork(1L))
        assertTrue(AutoDefaultQuality.isSlowNetwork(2_999L))
        assertFalse(AutoDefaultQuality.isSlowNetwork(3_000L))
        assertFalse(AutoDefaultQuality.isSlowNetwork(10_000L))
        // Zero / negative is the platform not knowing — a missing estimate
        // never penalises a link that might be fast.
        assertFalse(AutoDefaultQuality.isSlowNetwork(0L))
        assertFalse(AutoDefaultQuality.isSlowNetwork(-1L))
    }

    @Test
    fun `the default is fitted to the ladder, never a rung that does not exist`() {
        val full = listOf("2160p", "1080p", "720p", "480p")
        assertEquals("720p", AutoDefaultQuality.clampToLadder("720p", full))
        assertEquals("1080p", AutoDefaultQuality.clampToLadder("1080p", full))
        // No 1080p rung: a tablet starts at the highest rung at or below it.
        assertEquals("720p", AutoDefaultQuality.clampToLadder("1080p", listOf("720p", "480p")))
        // No rung at or below the target: the cheapest rung offered.
        assertEquals("720p", AutoDefaultQuality.clampToLadder("480p", listOf("1080p", "720p")))
        assertEquals("2160p", AutoDefaultQuality.clampToLadder("720p", listOf("2160p")))
        // Ladder order is irrelevant: the pick is by bitrate, not position.
        assertEquals("720p", AutoDefaultQuality.clampToLadder("1080p", listOf("480p", "720p")))
        assertNull(AutoDefaultQuality.clampToLadder("720p", emptyList()))
    }

    // ── the stall step-down ──────────────────────────────────────────────

    @Test
    fun `a single stall never steps down`() {
        val tracker = StallStepDown()
        tracker.noteBufferingStarted(0L)
        assertFalse(tracker.noteBufferingEnded(5_000L))
        assertFalse(tracker.consumePendingStepDown())
    }

    @Test
    fun `two stalls close together step down once`() {
        val tracker = StallStepDown()
        tracker.noteBufferingStarted(0L)
        assertFalse(tracker.noteBufferingEnded(5_000L))
        tracker.noteBufferingStarted(10_000L)
        assertTrue(tracker.noteBufferingEnded(15_000L))
        // One step costs one read: the flag does not stick for a second step.
        assertTrue(tracker.consumePendingStepDown())
        assertFalse(tracker.consumePendingStepDown())
    }

    @Test
    fun `a hiccup shorter than two seconds does not count as a stall`() {
        val tracker = StallStepDown()
        tracker.noteBufferingStarted(0L)
        assertFalse(tracker.noteBufferingEnded(1_500L))
        tracker.noteBufferingStarted(10_000L)
        assertFalse(tracker.noteBufferingEnded(11_500L))
        assertFalse(tracker.consumePendingStepDown())
    }

    @Test
    fun `two stalls far apart are not one pattern`() {
        val tracker = StallStepDown()
        tracker.noteBufferingStarted(0L)
        assertFalse(tracker.noteBufferingEnded(5_000L))
        // 100 s later: outside the 90 s window, the first stall aged out.
        tracker.noteBufferingStarted(100_000L)
        assertFalse(tracker.noteBufferingEnded(105_000L))
        assertFalse(tracker.consumePendingStepDown())
    }

    @Test
    fun `a stall that ends between ticks is not lost, and a double start is one stall`() {
        val tracker = StallStepDown()
        tracker.noteBufferingStarted(0L)
        tracker.noteBufferingStarted(1_000L) // same stall, re-reported
        assertFalse(tracker.noteBufferingEnded(5_000L))
        tracker.noteBufferingStarted(10_000L)
        // The due flag sticks until it is read, even across further closes.
        assertTrue(tracker.noteBufferingEnded(15_000L))
        assertTrue(tracker.noteBufferingEnded(20_000L))
        assertTrue(tracker.consumePendingStepDown())
    }

    @Test
    fun `an end with no open stall changes nothing, and reset clears everything`() {
        val tracker = StallStepDown()
        assertFalse(tracker.noteBufferingEnded(5_000L))
        tracker.noteBufferingStarted(0L)
        tracker.noteBufferingEnded(5_000L)
        tracker.reset()
        tracker.noteBufferingStarted(10_000L)
        // One stall after a reset is one stall, not the second of a pair.
        assertFalse(tracker.noteBufferingEnded(15_000L))
        assertFalse(tracker.consumePendingStepDown())
    }
}
