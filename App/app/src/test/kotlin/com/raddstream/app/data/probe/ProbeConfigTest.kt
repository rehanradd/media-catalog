package com.raddstream.app.data.probe

import com.google.gson.Gson
import com.raddstream.app.network.models.VipRemoteConfig
import com.raddstream.app.network.models.VipRemoteProbe
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The remote-config clamping (design §10.2): a bad value falls back,
 * never crashes, never buys an unbounded batch.
 */
class ProbeConfigTest {

    private val gson = Gson()

    @Test
    fun `a missing block reads as the shipped defaults`() {
        val config = ProbeConfig.resolve(null)
        assertEquals(ProbeConfig.DEFAULT, config)
        assertTrue(config.enabled)
        assertEquals(ProbeFrequency.DAILY, config.frequency)
        assertEquals(10, config.batchSize)
        assertEquals(100, config.dailyCap)
        assertEquals("hot_first", config.assignPolicy)
        assertEquals("", config.assignTarget)
        assertEquals(86400, config.minRecheckIntervalSeconds)
    }

    @Test
    fun `an unknown frequency reads as daily`() {
        val config = ProbeConfig.resolve(VipRemoteProbe(frequency = "hourly"))
        assertEquals(ProbeFrequency.DAILY, config.frequency)
        assertEquals(ProbeFrequency.EVERY_SESSION, ProbeConfig.resolve(VipRemoteProbe(frequency = "every_session")).frequency)
        assertEquals(ProbeFrequency.WEEKLY, ProbeConfig.resolve(VipRemoteProbe(frequency = "weekly")).frequency)
        assertEquals(ProbeFrequency.MONTHLY, ProbeConfig.resolve(VipRemoteProbe(frequency = "monthly")).frequency)
    }

    @Test
    fun `a batch size outside 1 to 50 reads as 10`() {
        assertEquals(10, ProbeConfig.resolve(VipRemoteProbe(batchSize = 0)).batchSize)
        assertEquals(10, ProbeConfig.resolve(VipRemoteProbe(batchSize = -3)).batchSize)
        assertEquals(10, ProbeConfig.resolve(VipRemoteProbe(batchSize = 51)).batchSize)
        assertEquals(10, ProbeConfig.resolve(VipRemoteProbe(batchSize = 500)).batchSize)
        assertEquals(1, ProbeConfig.resolve(VipRemoteProbe(batchSize = 1)).batchSize)
        assertEquals(50, ProbeConfig.resolve(VipRemoteProbe(batchSize = 50)).batchSize)
    }

    @Test
    fun `a daily cap below zero reads as 100 and above 1000 reads as 1000`() {
        assertEquals(100, ProbeConfig.resolve(VipRemoteProbe(dailyCap = -5)).dailyCap)
        assertEquals(1000, ProbeConfig.resolve(VipRemoteProbe(dailyCap = 5000)).dailyCap)
        assertEquals(250, ProbeConfig.resolve(VipRemoteProbe(dailyCap = 250)).dailyCap)
    }

    @Test
    fun `a daily cap of zero stays zero - it means no probing`() {
        assertEquals(0, ProbeConfig.resolve(VipRemoteProbe(dailyCap = 0)).dailyCap)
    }

    @Test
    fun `a re-check interval outside 3600 to 2592000 reads as the nearest bound`() {
        assertEquals(3600, ProbeConfig.resolve(VipRemoteProbe(minRecheckInterval = 60)).minRecheckIntervalSeconds)
        assertEquals(2592000, ProbeConfig.resolve(VipRemoteProbe(minRecheckInterval = 99_999_999)).minRecheckIntervalSeconds)
        assertEquals(3600, ProbeConfig.resolve(VipRemoteProbe(minRecheckInterval = 3600)).minRecheckIntervalSeconds)
        assertEquals(2592000, ProbeConfig.resolve(VipRemoteProbe(minRecheckInterval = 2592000)).minRecheckIntervalSeconds)
    }

    @Test
    fun `an unknown assign policy reads as hot_first and the target is trimmed`() {
        val config = ProbeConfig.resolve(VipRemoteProbe(assignPolicy = "random", assignTarget = "  hubcloud  "))
        assertEquals("hot_first", config.assignPolicy)
        assertEquals("hubcloud", config.assignTarget)
        assertEquals("work", ProbeConfig.resolve(VipRemoteProbe(assignPolicy = "work")).assignPolicy)
    }

    @Test
    fun `the kill switch decodes false and stays false`() {
        assertFalse(ProbeConfig.resolve(VipRemoteProbe(enabled = false)).enabled)
    }

    @Test
    fun `the servers published probe block decodes with its short key names`() {
        val config = gson.fromJson(
            """
            {"success": true, "probe": {
              "enabled": true, "frequency": "every_session", "batch_size": 25,
              "daily_cap": 200, "assign_policy": "oldest_first",
              "assign_target": "", "min_recheck_interval": 43200
            }}
            """.trimIndent(),
            VipRemoteConfig::class.java,
        )
        val probe = ProbeConfig.resolve(config.probe)
        assertTrue(probe.enabled)
        assertEquals(ProbeFrequency.EVERY_SESSION, probe.frequency)
        assertEquals(25, probe.batchSize)
        assertEquals(200, probe.dailyCap)
        assertEquals("oldest_first", probe.assignPolicy)
        assertEquals(43200, probe.minRecheckIntervalSeconds)
    }

    @Test
    fun `a body without a probe block leaves the probe field null`() {
        val config = gson.fromJson(
            """{"success": true, "currency": "PKR"}""",
            VipRemoteConfig::class.java,
        )
        assertEquals(null, config.probe)
        // …and the resolver answers the shipped defaults for it.
        assertEquals(ProbeConfig.DEFAULT, ProbeConfig.resolve(config.probe))
    }

    @Test
    fun `a malformed probe block still resolves to safe values`() {
        val probe = gson.fromJson(
            """{"frequency": "never", "batch_size": -1, "daily_cap": -1, "min_recheck_interval": 5}""",
            VipRemoteProbe::class.java,
        )
        val config = ProbeConfig.resolve(probe)
        assertEquals(ProbeFrequency.DAILY, config.frequency)
        assertEquals(10, config.batchSize)
        assertEquals(100, config.dailyCap)
        assertEquals(3600, config.minRecheckIntervalSeconds)
    }
}
