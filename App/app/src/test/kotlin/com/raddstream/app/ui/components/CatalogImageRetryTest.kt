package com.raddstream.app.ui.components

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Samsung RTL (v1.1.2, Issue 5): Salaar's poster URL is alive, yet the
 * phone showed the dark "SA" fallback — one transient fetch failure, and
 * Coil's single attempt left the tile failed for the whole visit. A failed
 * load now re-requests, bounded, and the fallback is tappable to try again.
 * The bound is what this pins: the first load plus two re-requests, then
 * no more automatic attempts — a permanently dead URL must not
 * re-request forever, and a tap (which is deliberate) is never bounded.
 */
class CatalogImageRetryTest {

    @Test
    fun retriesTheFirstTwoFailures() {
        assertTrue(shouldAutoRetryImage(attempt = 0))
        assertTrue(shouldAutoRetryImage(attempt = 1))
    }

    @Test
    fun stopsAutomaticRetriesAfterTheBound() {
        assertFalse(shouldAutoRetryImage(attempt = 2))
        assertFalse(shouldAutoRetryImage(attempt = 3))
        assertFalse(shouldAutoRetryImage(attempt = 99))
    }

    @Test
    fun respectsAnExplicitBound() {
        assertTrue(shouldAutoRetryImage(attempt = 0, maxAutoRetries = 1))
        assertFalse(shouldAutoRetryImage(attempt = 1, maxAutoRetries = 1))
        assertFalse(shouldAutoRetryImage(attempt = 0, maxAutoRetries = 0))
    }

    // ── Video audit issue 22 (Nov 2026): the delayed retry ────────────

    @Test
    fun delayedRetryFiresThreeTimes() {
        // Revyl 3407 (11 Dec 2026): one delayed retry stranded a poster
        // that stalled past the deadline twice — three gives a visible
        // tile ~60 s of second chances before it rests on the fallback.
        assertTrue(shouldDelayedRetryImage(delayedAttempts = 0))
        assertTrue(shouldDelayedRetryImage(delayedAttempts = 1))
        assertTrue(shouldDelayedRetryImage(delayedAttempts = 2))
    }

    @Test
    fun delayedRetryStopsAfterThree() {
        assertFalse(shouldDelayedRetryImage(delayedAttempts = 3))
        assertFalse(shouldDelayedRetryImage(delayedAttempts = 99))
    }
}
