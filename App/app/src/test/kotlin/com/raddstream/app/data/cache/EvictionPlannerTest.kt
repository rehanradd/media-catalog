package com.raddstream.app.data.cache

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class EvictionPlannerTest {

    private fun cand(
        id: String,
        size: Long,
        origin: CacheOrigin = CacheOrigin.AUTO_PREVIEW,
        lastAccess: Long = 0L,
        watch: Int = 0,
        running: Boolean = false,
        temp: Boolean = false,
        complete: Boolean = true,
    ) = EvictionCandidate(id, size, origin, lastAccess, watch, running, temp, complete)

    @Test
    fun `user kept and running-task files are never evicted`() {
        val candidates = listOf(
            cand("keep-user", 100, origin = CacheOrigin.USER_KEEP),
            cand("keep-running", 100, running = true),
            cand("evictable", 100),
        )
        val plan = EvictionPlanner.plan(candidates, bytesToFree = 100, nowElapsedRealtime = 0L)
        assertEquals(listOf("evictable"), plan.deletions.map { it.fileId })
        assertTrue(plan.sufficient)
        assertEquals(200L, plan.protectedBytesRetained)
    }

    @Test
    fun `least useful files are evicted first`() {
        val candidates = listOf(
            cand("junk-temp", 10, temp = true, complete = false),
            cand("incomplete", 10, complete = false),
            cand("old-zero-watch", 10, lastAccess = 0L, watch = 0),
            cand("recent-watched", 10, lastAccess = 999_999L, watch = 5),
        )
        val ordered = EvictionPlanner.orderedForEviction(candidates, nowElapsedRealtime = 1_000_000L)
        // temp junk first, then incomplete, then oldest-zero-watch, most-useful last.
        assertEquals("junk-temp", ordered.first().fileId)
        assertEquals("recent-watched", ordered.last().fileId)
    }

    @Test
    fun `more recently touched beats idle of same watch count`() {
        val idle = cand("idle", 10, lastAccess = 0L, watch = 1)
        val fresh = cand("fresh", 10, lastAccess = 999_999L, watch = 1)
        val ordered = EvictionPlanner.orderedForEviction(listOf(idle, fresh), nowElapsedRealtime = 1_000_000L)
        assertEquals(listOf("idle", "fresh"), ordered.map { it.fileId })
    }

    @Test
    fun `full disk frees enough by deleting least useful until target met`() {
        val candidates = listOf(
            cand("a", 300, temp = true, complete = false),
            cand("b", 300, watch = 0, lastAccess = 0L),
            cand("c", 5000, watch = 20, lastAccess = 1_000_000L),
        )
        val plan = EvictionPlanner.plan(candidates, bytesToFree = 500, nowElapsedRealtime = 1_000_000L)
        assertTrue(plan.sufficient)
        // frees the two least useful (300+300) and stops before touching the prized file c
        assertEquals(listOf("a", "b"), plan.deletions.map { it.fileId })
        assertEquals(600L, plan.freedBytes)
        assertFalse(plan.deletions.any { it.fileId == "c" })
    }

    @Test
    fun `insufficient evictable headroom is reported not forced`() {
        val candidates = listOf(
            cand("protected", 1000, origin = CacheOrigin.USER_KEEP),
            cand("small", 50),
        )
        val plan = EvictionPlanner.plan(candidates, bytesToFree = 10_000, nowElapsedRealtime = 0L)
        assertFalse(plan.sufficient)
        assertEquals(listOf("small"), plan.deletions.map { it.fileId })
    }

    @Test
    fun `admit rejects when a single file exceeds the per-file cap`() {
        val limits = StorageLimits(hardCeilingBytes = 10_000_000, lowStorageFloorBytes = 1_000, perFileMaxBytes = 2_000_000)
        val decision = EvictionPlanner.admit(
            requestedBytes = 3_000_000,
            currentUsedBytes = 0,
            osFreeBytes = 100_000_000,
            limits = limits,
            candidates = emptyList(),
            nowElapsedRealtime = 0L,
        )
        assertTrue(decision is AdmitDecision.RejectPerFileCap)
    }

    @Test
    fun `admit rejects when it would breach the hard ceiling`() {
        val limits = StorageLimits(hardCeilingBytes = 5_000_000, lowStorageFloorBytes = 1_000, perFileMaxBytes = 10_000_000)
        val decision = EvictionPlanner.admit(
            requestedBytes = 2_000_000,
            currentUsedBytes = 4_000_000, // only 1MB headroom under the ceiling
            osFreeBytes = 100_000_000,
            limits = limits,
            candidates = emptyList(),
            nowElapsedRealtime = 0L,
        )
        assertTrue(decision is AdmitDecision.RejectTooBigForCeiling)
    }

    @Test
    fun `admit evicts then admits when os free space is below the floor`() {
        val limits = StorageLimits(hardCeilingBytes = 10_000_000, lowStorageFloorBytes = 500, perFileMaxBytes = 10_000_000)
        val candidates = listOf(
            cand("evict-me", 1000, temp = true, complete = false),
            cand("prized", 999_999, watch = 10, lastAccess = 1L),
        )
        val decision = EvictionPlanner.admit(
            requestedBytes = 100,
            currentUsedBytes = 0,
            osFreeBytes = 200, // below the 500 floor -> must free 300 bytes
            limits = limits,
            candidates = candidates,
            nowElapsedRealtime = 0L,
        )
        assertTrue(decision is AdmitDecision.EvictThenAdmit)
        val plan = (decision as AdmitDecision.EvictThenAdmit).plan
        assertTrue(plan.sufficient)
        assertTrue(plan.deletions.map { it.fileId }.contains("evict-me"))
    }

    @Test
    fun `admit refuses when even eviction cannot clear the floor`() {
        val limits = StorageLimits(hardCeilingBytes = 10_000_000, lowStorageFloorBytes = 10_000, perFileMaxBytes = 10_000_000)
        val candidates = listOf(cand("tiny", 50), cand("kept", 1_000_000, origin = CacheOrigin.USER_KEEP))
        val decision = EvictionPlanner.admit(
            requestedBytes = 100,
            currentUsedBytes = 0,
            osFreeBytes = 0,
            limits = limits,
            candidates = candidates,
            nowElapsedRealtime = 0L,
        )
        assertTrue(decision is AdmitDecision.RejectNoEvictableHeadroom)
    }

    @Test
    fun `admit allows a zero or negative request`() {
        val limits = StorageLimits(hardCeilingBytes = 100, lowStorageFloorBytes = 100, perFileMaxBytes = 100)
        assertTrue(EvictionPlanner.admit(0, 0, 0, limits, emptyList(), 0L) is AdmitDecision.Admit)
    }

    // ── FIX 6 (C-4/C-5): ceiling eviction + keeps budget ─────────────────────

    private val GB = 1024L * 1024 * 1024

    @Test
    fun `admit evicts previews instead of rejecting when a keep exceeds ceiling headroom`() {
        // The audit's case: the cache sits at 4.9 GB of expirable previews under a 5 GB
        // ceiling and a 2 GB keep arrives — the old code refused with "storage full".
        val limits = StorageLimits(hardCeilingBytes = 5_000_000, lowStorageFloorBytes = 1_000, perFileMaxBytes = 10_000_000)
        val candidates = listOf(
            cand("old-preview", 2_000_000, lastAccess = 0L, watch = 0),
            cand("watched-preview", 2_900_000, lastAccess = 999_999L, watch = 5),
        )
        val decision = EvictionPlanner.admit(
            requestedBytes = 2_000_000,
            currentUsedBytes = 4_900_000,
            osFreeBytes = 100_000_000,
            limits = limits,
            candidates = candidates,
            nowElapsedRealtime = 1_000_000L,
            incomingOrigin = CacheOrigin.USER_KEEP,
        )
        assertTrue(decision is AdmitDecision.EvictThenAdmit)
        val plan = (decision as AdmitDecision.EvictThenAdmit).plan
        assertTrue(plan.sufficient)
        // Only the least-useful preview goes; the watched one and no keep is touched.
        assertEquals(listOf("old-preview"), plan.deletions.map { it.fileId })
        assertTrue(plan.keepsEvictions.isEmpty())
    }

    @Test
    fun `admit evicts previews instead of rejecting when a preview exceeds ceiling headroom`() {
        val limits = StorageLimits(hardCeilingBytes = 5_000_000, lowStorageFloorBytes = 1_000, perFileMaxBytes = 10_000_000)
        val candidates = listOf(cand("stale-preview", 2_000_000, lastAccess = 0L, watch = 0))
        val decision = EvictionPlanner.admit(
            requestedBytes = 2_000_000,
            currentUsedBytes = 4_900_000,
            osFreeBytes = 100_000_000,
            limits = limits,
            candidates = candidates,
            nowElapsedRealtime = 1_000_000L,
        )
        assertTrue(decision is AdmitDecision.EvictThenAdmit)
        val plan = (decision as AdmitDecision.EvictThenAdmit).plan
        assertTrue(plan.sufficient)
        assertEquals(listOf("stale-preview"), plan.deletions.map { it.fileId })
    }

    @Test
    fun `admit never evicts a user keep to make room for a preview`() {
        val limits = StorageLimits(hardCeilingBytes = 5_000_000, lowStorageFloorBytes = 1_000, perFileMaxBytes = 10_000_000)
        val candidates = listOf(cand("keep", 4_900_000, origin = CacheOrigin.USER_KEEP))
        val decision = EvictionPlanner.admit(
            requestedBytes = 2_000_000,
            currentUsedBytes = 4_900_000,
            osFreeBytes = 100_000_000,
            limits = limits,
            candidates = candidates,
            nowElapsedRealtime = 0L,
        )
        // Nothing evictable at all: the historical ceiling refusal stands.
        assertTrue(decision is AdmitDecision.RejectTooBigForCeiling)
    }

    @Test
    fun `admit evicts least-recently-used keeps when a new keep exceeds the keeps budget`() {
        val limits = StorageLimits(
            hardCeilingBytes = 10_000_000,
            lowStorageFloorBytes = 1_000,
            perFileMaxBytes = 10_000_000,
            keepsBudgetBytes = 1_000,
        )
        val candidates = listOf(
            cand("keep-old", 800, origin = CacheOrigin.USER_KEEP, lastAccess = 0L),
            cand("keep-new", 400, origin = CacheOrigin.USER_KEEP, lastAccess = 999_999L),
        )
        val decision = EvictionPlanner.admit(
            requestedBytes = 300,
            currentUsedBytes = 1_200,
            osFreeBytes = 100_000_000,
            limits = limits,
            candidates = candidates,
            nowElapsedRealtime = 1_000_000L,
            incomingOrigin = CacheOrigin.USER_KEEP,
        )
        assertTrue(decision is AdmitDecision.EvictThenAdmit)
        val plan = (decision as AdmitDecision.EvictThenAdmit).plan
        assertTrue(plan.sufficient)
        // The oldest keep goes; the newer keep and no preview is touched.
        assertEquals(listOf("keep-old"), plan.keepsEvictions.map { it.fileId })
        assertTrue(plan.deletions.isEmpty())
    }

    @Test
    fun `admit refuses when the keeps budget cannot be freed`() {
        val limits = StorageLimits(
            hardCeilingBytes = 10_000_000,
            lowStorageFloorBytes = 1_000,
            perFileMaxBytes = 10_000_000,
            keepsBudgetBytes = 1_000,
        )
        // The only keep is held by a running task, so the budget cannot evict it.
        val candidates = listOf(
            cand("keep-busy", 900, origin = CacheOrigin.USER_KEEP, running = true),
        )
        val decision = EvictionPlanner.admit(
            requestedBytes = 500,
            currentUsedBytes = 900,
            osFreeBytes = 100_000_000,
            limits = limits,
            candidates = candidates,
            nowElapsedRealtime = 0L,
            incomingOrigin = CacheOrigin.USER_KEEP,
        )
        assertTrue(decision is AdmitDecision.RejectKeepsBudgetExceeded)
        val rejection = decision as AdmitDecision.RejectKeepsBudgetExceeded
        assertEquals(900L, rejection.keepsUsedBytes)
        assertEquals(1_000L, rejection.keepsBudgetBytes)
    }

    @Test
    fun `keeps budget status warns from 75 percent full`() {
        val limits = StorageLimits(
            hardCeilingBytes = 10 * GB,
            lowStorageFloorBytes = 1_000,
            perFileMaxBytes = 10 * GB,
            keepsBudgetBytes = 8 * GB,
        )
        val below = EvictionPlanner.keepsBudgetStatus(
            listOf(cand("keep", 5 * GB, origin = CacheOrigin.USER_KEEP)), limits,
        )
        assertFalse(below.approachingBudget)
        assertFalse(below.overBudget)

        val approaching = EvictionPlanner.keepsBudgetStatus(
            listOf(cand("keep", 6 * GB, origin = CacheOrigin.USER_KEEP)), limits,
        )
        assertTrue(approaching.approachingBudget)
        assertFalse(approaching.overBudget)

        val over = EvictionPlanner.keepsBudgetStatus(
            listOf(cand("keep", 9 * GB, origin = CacheOrigin.USER_KEEP)), limits,
        )
        assertTrue(over.approachingBudget)
        assertTrue(over.overBudget)
    }
}
