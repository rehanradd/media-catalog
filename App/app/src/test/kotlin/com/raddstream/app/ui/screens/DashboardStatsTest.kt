package com.raddstream.app.ui.screens

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Audit Q13 (Dec 2026): the Dashboard stats row's "hours watched" string —
 * whole hours once an hour is reached, whole minutes below it.
 */
class DashboardStatsTest {

    @Test
    fun `zero minutes reads 0m`() {
        assertEquals("0m", formatWatchedHours(0L))
    }

    @Test
    fun `under an hour reads minutes`() {
        assertEquals("45m", formatWatchedHours(45L * 60_000L))
    }

    @Test
    fun `exactly one hour reads 1h`() {
        assertEquals("1h", formatWatchedHours(3_600_000L))
    }

    @Test
    fun `hours drop the minutes`() {
        assertEquals("3h", formatWatchedHours(3L * 3_600_000L + 45L * 60_000L))
    }
}
