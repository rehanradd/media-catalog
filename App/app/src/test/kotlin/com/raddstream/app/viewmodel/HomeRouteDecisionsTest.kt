package com.raddstream.app.viewmodel

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * FIX 9 (Home network calls, audit S-3): the per-session cache of the
 * v2-vs-v1 route decision, one entry per rail.
 *
 * A rail that falls back to v1 once — because v2 answered empty or did
 * not answer at all — goes straight to v1 on every later load in this
 * Home session, instead of paying the v2 probe again and then the v1
 * call. These pin the decision table, including that one rail's
 * fallback never moves the others.
 */
class HomeRouteDecisionsTest {

    @Test
    fun `a fresh rail tries v2 first`() {
        val decisions = HomeRouteDecisions()
        assertTrue(decisions.useV2("movie"))
        assertTrue(decisions.useV2("series"))
        assertTrue(decisions.useV2("most_sources"))
    }

    @Test
    fun `a rail v2 served keeps using v2`() {
        val decisions = HomeRouteDecisions()
        decisions.recordV2Served("movie")
        assertTrue(decisions.useV2("movie"))
    }

    @Test
    fun `a rail v2 did not serve goes straight to v1`() {
        val decisions = HomeRouteDecisions()
        decisions.recordV2NotServed("movie")
        assertFalse(decisions.useV2("movie"))
    }

    @Test
    fun `one rail falling back does not move the others`() {
        val decisions = HomeRouteDecisions()
        decisions.recordV2NotServed("movie")
        assertFalse(decisions.useV2("movie"))
        assertTrue(decisions.useV2("series"))
        assertTrue(decisions.useV2("recent"))
        assertTrue(decisions.useV2("most_sources"))
    }

    @Test
    fun `a rail that fell back comes back when v2 serves it again`() {
        val decisions = HomeRouteDecisions()
        decisions.recordV2NotServed("movie")
        assertFalse(decisions.useV2("movie"))
        decisions.recordV2Served("movie")
        assertTrue(decisions.useV2("movie"))
    }

    @Test
    fun `a served rail that later empties falls back`() {
        val decisions = HomeRouteDecisions()
        decisions.recordV2Served("movie")
        assertTrue(decisions.useV2("movie"))
        decisions.recordV2NotServed("movie")
        assertFalse(decisions.useV2("movie"))
    }

    @Test
    fun `each rail keeps its own decision`() {
        val decisions = HomeRouteDecisions()
        decisions.recordV2Served("movie")
        decisions.recordV2NotServed("series")
        assertTrue(decisions.useV2("movie"))
        assertFalse(decisions.useV2("series"))
        assertTrue(decisions.useV2("recent"))
    }
}
