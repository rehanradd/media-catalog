package com.raddstream.app.data.cache

import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * 1-23 hardening (Dec 2026): the Room cache rows store enums as their
 * [Enum.name] text, and the class KDoc promises "a future enum value never
 * crashes a read" — but the getters called `valueOf`, which throws
 * [IllegalArgumentException] on an unknown name. These getters are read on
 * the coordinator, sweep and UI paths, so one stale row could crash the
 * app. Unknown names now fall back to the row's own default.
 */
class CacheEntityEnumToleranceTest {

    @Test
    fun `an unknown task state reads as QUEUED`() {
        val entity = CacheTaskEntity(
            sourceKey = "key-1", releaseId = 1L, linkKind = "direct",
            currentUrl = "https://catalog.example/d/1", state = "BOGUS",
        )
        assertEquals(CacheTaskState.QUEUED, entity.stateEnum)
    }

    @Test
    fun `an unknown task priority reads as AUTO_PREVIEW`() {
        val entity = CacheTaskEntity(
            sourceKey = "key-1", releaseId = 1L, linkKind = "direct",
            currentUrl = "https://catalog.example/d/1", priority = "BOGUS",
        )
        assertEquals(CachePriority.AUTO_PREVIEW, entity.priorityEnum)
    }

    @Test
    fun `an unknown task origin reads as AUTO_PREVIEW`() {
        val entity = CacheTaskEntity(
            sourceKey = "key-1", releaseId = 1L, linkKind = "direct",
            currentUrl = "https://catalog.example/d/1", origin = "BOGUS",
        )
        assertEquals(CacheOrigin.AUTO_PREVIEW, entity.originEnum)
    }

    @Test
    fun `known task enum names still map exactly`() {
        val entity = CacheTaskEntity(
            sourceKey = "key-1", releaseId = 1L, linkKind = "direct",
            currentUrl = "https://catalog.example/d/1",
            state = "LOADING", priority = "USER_REQUESTED", origin = "USER_KEEP",
        )
        assertEquals(CacheTaskState.LOADING, entity.stateEnum)
        assertEquals(CachePriority.USER_REQUESTED, entity.priorityEnum)
        assertEquals(CacheOrigin.USER_KEEP, entity.originEnum)
    }

    @Test
    fun `an unknown file state reads as QUEUED and its snapshots do not throw`() {
        val entity = CacheFileEntity(
            fileId = "file-1", sourceKey = "key-1", taskId = 1L,
            path = "/tmp/file-1", sizeBytes = 100L,
            createdElapsedRealtime = 1L, lastAccessElapsedRealtime = 1L,
            state = "BOGUS", origin = "BOGUS",
        )
        assertEquals(CacheTaskState.QUEUED, entity.stateEnum)
        assertEquals(CacheOrigin.AUTO_PREVIEW, entity.originEnum)
        assertEquals(CacheOrigin.AUTO_PREVIEW, entity.toSnapshot(false).origin)
        assertEquals(CacheOrigin.AUTO_PREVIEW, entity.toEvictionCandidate(false).origin)
    }

    @Test
    fun `known file enum names still map exactly`() {
        val entity = CacheFileEntity(
            fileId = "file-1", sourceKey = "key-1", taskId = 1L,
            path = "/tmp/file-1", sizeBytes = 100L,
            createdElapsedRealtime = 1L, lastAccessElapsedRealtime = 1L,
            state = "COMPLETED", origin = "USER_KEEP",
        )
        assertEquals(CacheTaskState.COMPLETED, entity.stateEnum)
        assertEquals(CacheOrigin.USER_KEEP, entity.originEnum)
    }
}
