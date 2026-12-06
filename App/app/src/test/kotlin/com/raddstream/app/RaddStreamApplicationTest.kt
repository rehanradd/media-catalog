package com.raddstream.app

import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Pins the unit-test detection RaddStreamApplication uses to keep the real
 * remote-config watcher out of the test JVM: without it the watcher polls
 * the live server in tests and its deadman switch overwrites the DataStore
 * the watcher-discovery fixtures assert on (RemoteConfigWatcherDiscoveryTest
 * went red on an identical-code tip that way — the guard held, but the
 * saved address read ccwu.cc instead of the foreign server).
 */
class RaddStreamApplicationTest {

    @Test
    fun `isUnitTest is true under the unit-test runner`() {
        assertTrue(RaddStreamApplication.isUnitTest())
    }
}
