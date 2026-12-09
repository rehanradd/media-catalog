package com.raddstream.app.data.cache

import java.io.File
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Smart downloader (8 Dec 2026): the adoption decision is pinned with
 * in-memory fake DAOs — no Room, no disk, plain JUnit4 on the JVM.
 * Follows the OfflineCacheWiringTest fake pattern, trimmed to what the
 * decision reads.
 */
class SmartDownloadAdoptionTest {

    private class FakeTaskDao(var task: CacheTaskEntity? = null) : CacheTaskDao {
        override suspend fun insertIfAbsent(task: CacheTaskEntity): Long = -1L
        override suspend fun upsert(task: CacheTaskEntity): Long = task.id
        override suspend fun update(task: CacheTaskEntity) {}
        override suspend fun getById(id: Long): CacheTaskEntity? = task?.takeIf { it.id == id }
        override suspend fun getBySourceKey(sourceKey: String): CacheTaskEntity? =
            task?.takeIf { it.sourceKey == sourceKey }

        override fun observeBySourceKey(sourceKey: String): Flow<CacheTaskEntity?> =
            MutableStateFlow(task?.takeIf { it.sourceKey == sourceKey })

        override suspend fun listByStates(states: List<String>): List<CacheTaskEntity> = emptyList()
        override suspend fun listSchedulable(nowElapsed: Long): List<CacheTaskEntity> = emptyList()
        override suspend fun listLoading(): List<CacheTaskEntity> = emptyList()
        override fun observeAllActive(): Flow<List<CacheTaskEntity>> = flowOf(emptyList())
        override suspend fun listAllActive(): List<CacheTaskEntity> = emptyList()
        override suspend fun transition(id: Long, from: String, to: String): Int = 0
        override suspend fun recordProgress(
            id: Long,
            downloadedBytes: Long,
            verifiedPrefixBytes: Long,
            totalSizeBytes: Long,
            resumeToken: String,
            currentUrl: String,
        ) {
        }

        override suspend fun recordRetryState(
            id: Long,
            state: String,
            attempt: Int,
            nextRetryAt: Long,
            error: String?,
        ) {
        }

        override suspend fun setParkReason(id: Long, reason: String?) {}
        override suspend fun setNextRetryAt(id: Long, at: Long) {}
        override suspend fun clearRetryGate(id: Long) {}
        override suspend fun promoteToUserKeep(id: Long) {}
        override suspend fun reResolveWithNewUrl(id: Long, newUrl: String) {}
        override suspend fun deleteById(id: Long) {}
        override suspend fun countRunning(): Int = 0
    }

    private class FakeManifestDao(var prefix: Long = 0L) : ByteRangeManifestDao {
        override suspend fun insertAll(rows: List<ByteRangeManifestEntity>) {}
        override suspend fun deleteForTask(taskId: Long) {}
        override suspend fun getForTask(taskId: Long): List<ByteRangeManifestEntity> = emptyList()
        override suspend fun contiguousPrefix(taskId: Long): Long = prefix
        override suspend fun committedBytes(taskId: Long): Long = prefix
        override suspend fun clear(taskId: Long) {}
    }

    private class FakeFileDao(var files: List<CacheFileEntity> = emptyList()) : CacheFileDao {
        override suspend fun upsert(file: CacheFileEntity) {}
        override suspend fun update(file: CacheFileEntity) {}
        override suspend fun getById(fileId: String): CacheFileEntity? = null
        override suspend fun getBySourceKey(sourceKey: String): List<CacheFileEntity> =
            files.filter { it.sourceKey == sourceKey }

        override suspend fun listByTask(taskId: Long): List<CacheFileEntity> = emptyList()
        override suspend fun listLive(): List<CacheFileEntity> = emptyList()
        override suspend fun totalBytesUsed(): Long = 0L
        override suspend fun runningTaskFileIds(): List<String> = emptyList()
        override suspend fun touchOnPlay(fileId: String, now: Long) {}
        override suspend fun promoteOriginForTask(taskId: Long) {}
        override suspend fun setState(fileId: String, state: String) {}
        override suspend fun deleteById(fileId: String) {}
    }

    private val handle = "opaque-handle-720p"
    private val sourceKey = KeepIdentity.sourceKeyFor(handle)
    private val tmpDir = File(System.getProperty("java.io.tmpdir")!!, "smartdl-adoption-test").apply { mkdirs() }

    private fun task(
        printLabel: String = "720p",
        linkKind: String = KeepIdentity.KIND_PROGRESSIVE,
        totalSizeBytes: Long = 1_000L,
    ) = CacheTaskEntity(
        id = 1L,
        sourceKey = sourceKey,
        releaseId = 0L,
        linkKind = linkKind,
        currentUrl = "https://example.invalid/stream?id=$handle",
        printLabel = printLabel,
        totalSizeBytes = totalSizeBytes,
    )

    private fun cacheFile(bytes: Int): File {
        val file = File.createTempFile("smartdl-", ".part", tmpDir)
        file.outputStream().use { it.write(ByteArray(bytes) { (it % 251).toByte() }) }
        return file
    }

    private fun fileEntity(file: File) = CacheFileEntity(
        fileId = sourceKey,
        sourceKey = sourceKey,
        taskId = 1L,
        path = file.absolutePath,
        sizeBytes = file.length(),
        createdElapsedRealtime = 0L,
        lastAccessElapsedRealtime = 0L,
    )

    private fun adoption(
        task: CacheTaskEntity? = task(),
        prefix: Long = 400L,
        files: List<CacheFileEntity> = listOf(fileEntity(cacheFile(400))),
    ) = SmartDownloadAdoption(FakeTaskDao(task), FakeManifestDao(prefix), FakeFileDao(files))

    @Test
    fun `quality match reuses the verified prefix`() = runBlocking {
        val decision = adoption().decide(handle, "720p")
        assertTrue(decision is ReuseDecision.Reuse)
        val reuse = decision as ReuseDecision.Reuse
        assertEquals(400L, reuse.prefixBytes)
        assertEquals(1_000L, reuse.totalBytes)
    }

    @Test
    fun `quality mismatch names the watched label`() = runBlocking {
        val decision = adoption(task(printLabel = "480p")).decide(handle, "1080p")
        assertEquals(ReuseDecision.QualityMismatch("480p"), decision)
    }

    @Test
    fun `hls task never reuses`() = runBlocking {
        val decision = adoption(task(linkKind = CacheCoordinator.KIND_HLS)).decide(handle, "720p")
        assertEquals(ReuseDecision.NoReuse, decision)
    }

    @Test
    fun `dash task never reuses`() = runBlocking {
        // 9 Dec 2026 (G4): a DASH keep has no single file to adopt either —
        // its bytes are manifest + segments in the shared Media3 cache.
        val decision = adoption(task(linkKind = CacheCoordinator.KIND_DASH)).decide(handle, "720p")
        assertEquals(ReuseDecision.NoReuse, decision)
    }

    @Test
    fun `no task means no reuse`() = runBlocking {
        val decision = adoption(task = null).decide(handle, "720p")
        assertEquals(ReuseDecision.NoReuse, decision)
    }

    @Test
    fun `zero prefix means no reuse`() = runBlocking {
        val decision = adoption(prefix = 0L).decide(handle, "720p")
        assertEquals(ReuseDecision.NoReuse, decision)
    }

    @Test
    fun `missing cache file means no reuse`() = runBlocking {
        val decision = adoption(files = emptyList()).decide(handle, "720p")
        assertEquals(ReuseDecision.NoReuse, decision)
    }

    @Test
    fun `cache file shorter than the prefix means no reuse`() = runBlocking {
        val short = fileEntity(cacheFile(100))
        val decision = adoption(files = listOf(short)).decide(handle, "720p")
        assertEquals(ReuseDecision.NoReuse, decision)
    }

    @Test
    fun `blank handle means no reuse`() = runBlocking {
        val decision = adoption().decide("", "720p")
        assertEquals(ReuseDecision.NoReuse, decision)
    }

    @Test
    fun `blank task label does not block reuse`() = runBlocking {
        val decision = adoption(task(printLabel = "")).decide(handle, "720p")
        assertTrue(decision is ReuseDecision.Reuse)
    }
}
