package com.raddstream.app.data.cache

import com.raddstream.app.repository.CacheRepository
import com.raddstream.app.repository.KeepOutcome
import java.io.File
import javax.inject.Provider
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Wiring-level tests for the offline keep feature. They use hand-written fakes for the Room DAOs,
 * the storage gate, the resolver and the byte mover, but drive the REAL [CacheCoordinator],
 * [CacheRepository] and [RoomCacheSweepStore] / [CacheSweeper] — so the state machine, the free-space
 * admission, the resume identity and the TTL auto-delete are exercised exactly as the app runs them.
 *
 * Plain JUnit4 on the JVM only (no Robolectric, no device, no MockWebServer): every suspend call is
 * driven with [runBlocking], and the coordinator is given an unconfined scope so a launched task
 * completes synchronously inside the enqueue call.
 */
class OfflineCacheWiringTest {

    // ── fake DAO: tasks ────────────────────────────────────────────────────────

    private class FakeTaskDao : CacheTaskDao {
        val rows = LinkedHashMap<Long, CacheTaskEntity>()
        private var nextId = 1L
        private val snapshot = MutableStateFlow<List<CacheTaskEntity>>(emptyList())
        var reResolvedUrlSeen: String? = null

        private fun publish() { snapshot.value = rows.values.toList() }
        private fun put(task: CacheTaskEntity): Long {
            val id = if (task.id == 0L) nextId++ else task.id
            rows[id] = task.copy(id = id)
            publish()
            return id
        }

        override suspend fun insertIfAbsent(task: CacheTaskEntity): Long {
            rows.values.firstOrNull { it.sourceKey == task.sourceKey }?.let { return -1L }
            return put(task)
        }

        override suspend fun upsert(task: CacheTaskEntity): Long {
            val existing = if (task.id != 0L) rows[task.id]
            else rows.values.firstOrNull { it.sourceKey == task.sourceKey }
            return put(if (existing != null) task.copy(id = existing.id) else task)
        }

        override suspend fun update(task: CacheTaskEntity) { put(task) }

        override suspend fun getById(id: Long): CacheTaskEntity? = rows[id]

        override suspend fun getBySourceKey(sourceKey: String): CacheTaskEntity? =
            rows.values.firstOrNull { it.sourceKey == sourceKey }

        override fun observeBySourceKey(sourceKey: String) =
            snapshot.map { list -> list.firstOrNull { it.sourceKey == sourceKey } }

        override suspend fun listByStates(states: List<String>): List<CacheTaskEntity> =
            rows.values.filter { it.state in states }

        override suspend fun listSchedulable(nowElapsed: Long): List<CacheTaskEntity> =
            rows.values.filter {
                it.state in setOf(
                    CacheTaskState.QUEUED.name, CacheTaskState.LOADING.name,
                    CacheTaskState.PAUSED.name, CacheTaskState.FAILED.name,
                ) && it.nextRetryAtElapsedRealtime <= nowElapsed
            }

        override suspend fun listLoading(): List<CacheTaskEntity> =
            rows.values.filter { it.state == CacheTaskState.LOADING.name }

        override fun observeAllActive() = snapshot.map { list ->
            list.filter { it.state != CacheTaskState.DELETED.name }
                .sortedByDescending { it.createdAtWallClock }
        }

        override suspend fun listAllActive(): List<CacheTaskEntity> =
            rows.values.filter { it.state != CacheTaskState.DELETED.name }
                .sortedByDescending { it.createdAtWallClock }

        override suspend fun transition(id: Long, from: String, to: String): Int {
            val row = rows[id] ?: return 0
            if (row.state != from) return 0
            rows[id] = row.copy(state = to)
            publish()
            return 1
        }

        override suspend fun recordProgress(
            id: Long, downloadedBytes: Long, verifiedPrefixBytes: Long,
            totalSizeBytes: Long, resumeToken: String, currentUrl: String,
        ) {
            val row = rows[id] ?: return
            rows[id] = row.copy(
                downloadedBytes = downloadedBytes, verifiedPrefixBytes = verifiedPrefixBytes,
                totalSizeBytes = if (totalSizeBytes > 0) totalSizeBytes else row.totalSizeBytes,
                resumeToken = resumeToken, currentUrl = currentUrl,
            )
            publish()
        }

        override suspend fun recordRetryState(id: Long, state: String, attempt: Int, nextRetryAt: Long, error: String?) {
            val row = rows[id] ?: return
            rows[id] = row.copy(state = state, attempt = attempt, nextRetryAtElapsedRealtime = nextRetryAt, lastError = error)
            publish()
        }

        override suspend fun setParkReason(id: Long, reason: String?) {
            val row = rows[id] ?: return
            rows[id] = row.copy(lastError = reason)
            publish()
        }

        override suspend fun setNextRetryAt(id: Long, at: Long) {
            val row = rows[id] ?: return
            rows[id] = row.copy(nextRetryAtElapsedRealtime = at)
            publish()
        }

        override suspend fun clearRetryGate(id: Long) {
            val row = rows[id] ?: return
            rows[id] = row.copy(nextRetryAtElapsedRealtime = 0, lastError = null)
            publish()
        }

        override suspend fun promoteToUserKeep(id: Long) {
            val row = rows[id] ?: return
            rows[id] = row.copy(priority = CachePriority.USER_REQUESTED.name, origin = CacheOrigin.USER_KEEP.name)
            publish()
        }

        override suspend fun reResolveWithNewUrl(id: Long, newUrl: String) {
            val row = rows[id] ?: return
            reResolvedUrlSeen = newUrl
            rows[id] = row.copy(currentUrl = newUrl, state = CacheTaskState.QUEUED.name, nextRetryAtElapsedRealtime = 0, lastError = null)
            publish()
        }

        override suspend fun deleteById(id: Long) { rows.remove(id); publish() }

        override suspend fun countRunning(): Int = rows.values.count {
            it.state == CacheTaskState.QUEUED.name || it.state == CacheTaskState.LOADING.name
        }
    }

    // ── fake DAO: files ────────────────────────────────────────────────────────

    private class FakeFileDao(private val taskDao: FakeTaskDao) : CacheFileDao {
        val rows = LinkedHashMap<String, CacheFileEntity>()
        val deleted = mutableListOf<String>()

        private fun runningIds(): Set<String> = taskDao.rows.values
            .filter { it.state == CacheTaskState.QUEUED.name || it.state == CacheTaskState.LOADING.name }
            .mapNotNull { id -> rows.values.firstOrNull { it.taskId == id.id }?.fileId }
            .toSet()

        override suspend fun upsert(file: CacheFileEntity) { rows[file.fileId] = file }
        override suspend fun update(file: CacheFileEntity) { rows[file.fileId] = file }
        override suspend fun getById(fileId: String): CacheFileEntity? = rows[fileId]
        override suspend fun getBySourceKey(sourceKey: String): List<CacheFileEntity> =
            rows.values.filter { it.sourceKey == sourceKey }
        override suspend fun listByTask(taskId: Long): List<CacheFileEntity> =
            rows.values.filter { it.taskId == taskId }
        override suspend fun listLive(): List<CacheFileEntity> =
            rows.values.filter { it.state != CacheTaskState.DELETED.name }
        override suspend fun totalBytesUsed(): Long =
            rows.values.filter { it.state != CacheTaskState.DELETED.name }.sumOf { it.sizeBytes }
        override suspend fun runningTaskFileIds(): List<String> = runningIds().toList()
        override suspend fun touchOnPlay(fileId: String, now: Long) {
            rows[fileId]?.let { rows[fileId] = it.copy(lastAccessElapsedRealtime = now, watchCount = it.watchCount + 1) }
        }
        override suspend fun promoteOriginForTask(taskId: Long) {
            // Mirrors the real query exactly: origin and nothing else. A promotion that also stamped
            // isComplete/state would be the lie the deleted commitAsUserKeep used to tell.
            rows.values.filter { it.taskId == taskId }.forEach {
                rows[it.fileId] = it.copy(origin = CacheOrigin.USER_KEEP.name)
            }
        }
        override suspend fun setState(fileId: String, state: String) {
            rows[fileId]?.let { rows[fileId] = it.copy(state = state) }
        }
        override suspend fun deleteById(fileId: String) { rows.remove(fileId); deleted.add(fileId) }
    }

    // ── fake DAO: byte ledger ───────────────────────────────────────────────────

    private class FakeManifestDao : ByteRangeManifestDao {
        val rows = mutableListOf<ByteRangeManifestEntity>()
        override suspend fun insertAll(rows: List<ByteRangeManifestEntity>) { this.rows.addAll(rows) }
        override suspend fun deleteForTask(taskId: Long) { rows.removeAll { it.taskId == taskId } }
        override suspend fun getForTask(taskId: Long): List<ByteRangeManifestEntity> =
            rows.filter { it.taskId == taskId }.sortedBy { it.start }
        override suspend fun contiguousPrefix(taskId: Long): Long =
            rows.filter { it.taskId == taskId && it.start == 0L }.maxOfOrNull { it.end } ?: 0L
        override suspend fun committedBytes(taskId: Long): Long =
            rows.filter { it.taskId == taskId }.sumOf { it.end - it.start }
        override suspend fun clear(taskId: Long) { rows.removeAll { it.taskId == taskId } }
    }

    // ── fake storage gate ───────────────────────────────────────────────────────

    private class FakeStorage(
        var limits: StorageLimits = StorageLimits(hardCeilingBytes = 10L * 1024 * 1024 * 1024, lowStorageFloorBytes = 0L, perFileMaxBytes = 10L * 1024 * 1024 * 1024),
        var osFree: Long = 10L * 1024 * 1024 * 1024,
        var workspaceUsed: Long = 0L,
        var candidates: List<EvictionCandidate> = emptyList(),
    ) : StorageGate {
        val deleted = mutableListOf<String>()
        override suspend fun osFreeBytes(): Long = osFree
        override suspend fun workspaceUsedBytes(): Long = workspaceUsed
        override fun limits(): StorageLimits = limits
        override suspend fun currentCandidates(nowElapsedRealtime: Long): List<EvictionCandidate> = candidates
        override suspend fun openForWrite(fileId: String, size: Long?): File =
            File.createTempFile("cache-fake-", ".part").apply { deleteOnExit() }
        override fun deleteOnDisk(fileId: String) { deleted.add(fileId) }
    }

    // ── fake resolver + factory ─────────────────────────────────────────────────

    private class FakeResolver : SourceResolver {
        var askedSourceKey: String? = null
        var next: ResolvedSource? = null
        override suspend fun reResolve(sourceKey: String, releaseId: Long): ResolvedSource? {
            askedSourceKey = sourceKey
            return next
        }
    }

    private class FakeFactory(val baseUrl: String) : KeepSourceFactory {
        var metaMimeType: String? = null
        var metaSize: Long? = null
        var lastPostIdSeen: Int? = null
        override suspend fun seedForKeep(handle: String, sizeBytes: Long?, resumable: Boolean, postId: Int): KeepSeed? {
            lastPostIdSeen = postId
            val clean = handle.trim().takeIf { it.isNotEmpty() } ?: return null
            return KeepSeed(
                sourceKey = KeepIdentity.sourceKeyFor(clean),
                handle = clean,
                redirectUrl = "$baseUrl/api/v1/stream?id=$clean",
                linkKind = KeepIdentity.linkKindFor(metaMimeType, null),
                releaseId = postId.toLong(),
                totalSizeBytes = sizeBytes?.takeIf { it > 0 } ?: metaSize ?: 0L,
            )
        }
        override suspend fun refreshUrl(handle: String): String = "$baseUrl/api/v1/stream?id=$handle"
    }

    // ── fake byte mover ─────────────────────────────────────────────────────────

    /** Returns the scripted [FetchOutcome]s in order, capturing the task and the mode it saw. */
    private class FakeAhead(private vararg val outcomes: FetchOutcome) : AheadExecutor {
        val seenTasks = mutableListOf<CacheTaskEntity>()
        val seenModes = mutableListOf<FetchMode>()
        var index = 0
        /** When set, the next pass suspends on this gate instead of answering — a running download. */
        var gate: CompletableDeferred<FetchOutcome>? = null
        override suspend fun run(task: CacheTaskEntity, mode: FetchMode, playhead: PlayheadProvider): FetchOutcome {
            seenTasks.add(task)
            seenModes.add(mode)
            gate?.let { return it.await() }
            val outcome = outcomes.getOrElse(index) { outcomes.last() }
            index++
            return outcome
        }
    }

    // ── no-network client: the real fetchers must never emit a request ────────

    /**
     * An OkHttpClient that can never reach a network (prod-leak audit S3,
     * 2026-11-20): `RangeByteFetcher` and `HlsAheadBuffer` are concrete classes,
     * so the wiring cannot hand them a fake the way it hands the ahead executor
     * a [FakeAhead] — but it can hand them a client whose every call fails
     * loudly instead of fetching. The only thing that stood between these two
     * real fetchers and the network was the factory's `catalog.test` base URL;
     * now the client itself refuses. Any future test path that actually drives
     * one of them errors here, in the open, instead of fetching.
     */
    private class NoNetworkClient {
        var attemptedCalls = 0
            private set

        fun build(): okhttp3.OkHttpClient = okhttp3.OkHttpClient.Builder()
            .addInterceptor { chain ->
                attemptedCalls++
                throw AssertionError(
                    "OfflineCacheWiringTest: a real fetcher tried to fetch " +
                        chain.request().url + " — no network in tests",
                )
            }
            .build()
    }

    private fun newTask(
        handle: String,
        id: Long,
        state: CacheTaskState,
        url: String,
        downloaded: Long = 0,
        total: Long = 1000,
    ) = CacheTaskEntity(
        id = id,
        sourceKey = KeepIdentity.sourceKeyFor(handle),
        releaseId = KeepIdentity.KEEP_RELEASE_ID,
        linkKind = KeepIdentity.KIND_PROGRESSIVE,
        currentUrl = url,
        resourceId = handle,
        totalSizeBytes = total,
        downloadedBytes = downloaded,
        origin = CacheOrigin.AUTO_PREVIEW.name,
        priority = CachePriority.USER_REQUESTED.name,
        state = state.name,
    )

    private class Wiring(
        val taskDao: FakeTaskDao,
        val fileDao: FakeFileDao,
        val manifestDao: FakeManifestDao,
        val storage: FakeStorage,
        val resolver: FakeResolver,
        val ahead: FakeAhead,
        val coordinator: CacheCoordinator,
        val factory: FakeFactory,
        val repository: CacheRepository,
        val clock: FixedUptimeClock,
        val noNetwork: NoNetworkClient,
    )

    private fun wiring(
        ctx: CoroutineContext,
        ahead: FakeAhead,
        storage: FakeStorage = FakeStorage(),
        network: NetworkClass = NetworkClass.WIFI,
    ): Wiring {
        val taskDao = FakeTaskDao()
        val fileDao = FakeFileDao(taskDao)
        val manifestDao = FakeManifestDao()
        val resolver = FakeResolver()
        val clock = FixedUptimeClock(0L)
        // A scope sharing the runBlocking event loop (single-threaded) so the coordinator's
        // job-then-launch ordering holds exactly as it does on Dispatchers.Default in production,
        // while every fake stays on one thread (no cross-thread map races).
        val scope = CoroutineScope(ctx + SupervisorJob())
        // The real fetchers ride a client that can never emit a request (S3):
        // no test path drives them — progressive tasks go through FakeAhead,
        // HLS tasks and the no-range fallback are never scripted here — and if
        // one ever is, the call fails loudly above instead of fetching.
        val noNetwork = NoNetworkClient()
        val coordinator = CacheCoordinator(
            scope = scope,
            taskDao = taskDao,
            manifestDao = manifestDao,
            fileDao = fileDao,
            aheadFetcher = ahead,
            rangeFetcher = RangeByteFetcher(noNetwork.build()),
            hlsBuffer = HlsAheadBuffer(noNetwork.build(), clock),
            storage = storage,
            resolver = resolver,
            clock = clock,
            policy = SchedulerPolicy(maxConcurrent = 2, allowAutoPreviewOnMobile = false),
            networkProvider = { network },
        )
        val factory = FakeFactory("https://catalog.test")
        val repository = CacheRepository(coordinator, taskDao, factory, storage, clock)
        return Wiring(taskDao, fileDao, manifestDao, storage, resolver, ahead, coordinator, factory, repository, clock, noNetwork)
    }

    /** Let the queued engine pass run to a terminal state on the shared event loop. */
    private suspend fun awaitState(dao: FakeTaskDao, id: Long, expected: CacheTaskState) {
        var guard = 0
        while (dao.getById(id)?.stateEnum != expected && guard++ < MAX_EVENT_LOOP_PUMPS) yield()
    }

    /** Let the engine run until the byte mover has seen [count] passes. */
    private suspend fun awaitPasses(ahead: FakeAhead, count: Int) {
        var guard = 0
        while (ahead.seenTasks.size < count && guard++ < MAX_EVENT_LOOP_PUMPS) yield()
    }

    /** Drain the event loop a fixed number of times: proof that nothing further was started. */
    private suspend fun pump(times: Int = 20) {
        repeat(times) { yield() }
    }

    // ── (a) enqueue → task → progresses through the real state machine ──────────

    @Test
    fun `keep enqueues a task and the engine drives it to completion`() = runBlocking {
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED))
        val outcome = w.repository.keep(handle = "HDL-1", title = "Some Work", sizeBytes = 2000, resumable = true, printLabel = "1080p")

        val taskId = when (outcome) {
            is KeepOutcome.Enqueued -> outcome.taskId
            else -> error("expected Enqueued, got $outcome")
        }
        awaitState(w.taskDao, taskId, CacheTaskState.COMPLETED)
        val stored = w.taskDao.getById(taskId)!!
        assertEquals("the whole download ran to 100% through the real state machine", CacheTaskState.COMPLETED.name, stored.state)
        assertEquals(CachePriority.USER_REQUESTED.name, stored.priority)
        assertEquals(CacheOrigin.AUTO_PREVIEW.name, stored.origin)
        assertEquals("the redirector handle is the only source identity stored", "HDL-1", stored.resourceId)
        assertTrue(w.taskDao.listAllActive().single().id == taskId)
    }

    @Test
    fun `keep of the same handle twice does not start a second download`() = runBlocking {
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED))
        val first = w.repository.keep("HDL-2", "Work", 2000, true)
        assertTrue(first is KeepOutcome.Enqueued)
        (first as KeepOutcome.Enqueued).taskId.let { awaitState(w.taskDao, it, CacheTaskState.COMPLETED) }
        val second = w.repository.keep("HDL-2", "Work", 2000, true)
        assertTrue("second tap must be AlreadyKept, not a new task", second is KeepOutcome.AlreadyKept)
        assertEquals(1, w.taskDao.rows.size)
    }

    // ── (a2) the real fetchers can never reach a network (prod-leak audit S3) ──

    @Test
    fun `the real fetchers never emit a request while the engine drives a keep`() = runBlocking {
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED))
        val taskId = (w.repository.keep("HDL-NN", "Work", 2000, resumable = true) as KeepOutcome.Enqueued).taskId
        awaitState(w.taskDao, taskId, CacheTaskState.COMPLETED)

        assertEquals("no path the engine drove reached a real fetcher", 0, w.noNetwork.attemptedCalls)
        assertTrue("the factory base URL stays an unroutable .test domain",
            java.net.URI(w.factory.baseUrl).host.endsWith(".test"))
    }

    // ── (b) StorageGate refusal surfaced honestly, not silently dropped ─────────

    @Test
    fun `keep is refused honestly when the file cannot fit the ceiling`() = runBlocking {
        val tight = FakeStorage(limits = StorageLimits(hardCeilingBytes = 1000, lowStorageFloorBytes = 0, perFileMaxBytes = 100_000))
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED), storage = tight)
        val outcome = w.repository.keep("HDL-3", "Work", 5000, true)

        assertTrue("must surface NoSpace, not drop silently", outcome is KeepOutcome.NoSpace)
        assertEquals("a refused keep must NOT be inserted into the queue", 0, w.taskDao.rows.size)
    }

    // ── (c) resume uses stored currentUrl + identity digest, not a re-fetch ─────

    @Test
    fun `a rotted source resumes from its identity digest and adopted bytes`() = runBlocking {
        val handle = "HDL-4"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val oldUrl = "https://catalog.test/api/v1/stream?id=$handle"
        val newUrl = "https://catalog.test/api/v1/stream?id=$handle&fresh=1"
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.NEEDS_RERESOLVE, FetchOutcome.COMPLETED))

        w.taskDao.insertIfAbsent(newTask(handle, id = 100L, state = CacheTaskState.QUEUED, url = oldUrl, downloaded = 400, total = 1000))
        // 400 bytes already verified on disk under this identity
        w.manifestDao.insertAll(listOf(ByteRangeManifestEntity(taskId = 100L, start = 0L, end = 400L, committedElapsedRealtime = 0L)))
        w.resolver.next = ResolvedSource(releaseId = KeepIdentity.KEEP_RELEASE_ID, linkKind = KeepIdentity.KIND_PROGRESSIVE, url = newUrl, resourceId = handle, sizeBytes = 1000)

        w.coordinator.startTask(sourceKey)
        awaitState(w.taskDao, 100L, CacheTaskState.COMPLETED)

        val after = w.taskDao.getBySourceKey(sourceKey)!!
        assertEquals("re-resolve is keyed by the identity digest, never a fresh seed", sourceKey, w.resolver.askedSourceKey)
        assertEquals("resume swaps only the URL, adopting the stored identity", newUrl, after.currentUrl)
        assertEquals(CacheTaskState.COMPLETED.name, after.state)
        assertEquals("the already-held 400 bytes survive the re-resolve (no re-fetch from zero)", 400L, w.manifestDao.committedBytes(100L))
        assertNotNull(w.taskDao.reResolvedUrlSeen)
    }

    @Test
    fun `resolver recovers the opaque handle from our own redirector url`() {
        val decoded = KeepIdentity.handleFromRedirectorUrl("https://catalog.test/api/v1/stream?id=abc%2Fdef")
        assertEquals("the handle is url-decoded back to the exact server string", "abc/def", decoded)
        assertNull("a non-redirector address seeds nothing", KeepIdentity.handleFromRedirectorUrl("https://other-host.example/media.mp4"))
    }

    @Test
    fun `linkKindFor with a file kind stays progressive even for an hls mime`() {
        // 3 Dec 2026 (inventory 1-20): the descriptor names a file, so the
        // mpegurl mime must not push it to the keep engine — the device-file
        // path's gates run there instead.
        assertEquals(
            KeepIdentity.KIND_PROGRESSIVE,
            KeepIdentity.linkKindFor("application/vnd.apple.mpegurl", null, "file", null),
        )
        assertEquals(
            KeepIdentity.KIND_PROGRESSIVE,
            KeepIdentity.linkKindFor("application/vnd.apple.mpegurl", null, null, 1_045_590_762L),
        )
        // A genuine playlist still goes to the engine.
        assertEquals(
            CacheCoordinator.KIND_HLS,
            KeepIdentity.linkKindFor("application/vnd.apple.mpegurl", null, "playlist", 1_157L),
        )
    }

    // ── 9 Dec 2026 (G4): DASH is its own engine kind ─────────────────────
    //
    // A DASH descriptor used to fall through to progressive — the keep
    // then fetched an .mpd manifest as if it were a byte-range file.
    // It now routes to KIND_DASH, with the same file-signal guards as
    // HLS: a file kind or a file-sized total still names a file.

    @Test
    fun `linkKindFor routes a dash manifest to the dash kind`() {
        assertEquals(
            CacheCoordinator.KIND_DASH,
            KeepIdentity.linkKindFor("application/dash+xml", null, "dash_manifest", 2_048L),
        )
        assertEquals(
            CacheCoordinator.KIND_DASH,
            KeepIdentity.linkKindFor("application/dash+xml", null, "dash", null),
        )
        // A live resolve names the method ("url") — mime + size decide.
        assertEquals(
            CacheCoordinator.KIND_DASH,
            KeepIdentity.linkKindFor("application/dash+xml", null, "url", 2_048L),
        )
        // An .mpd URL names a manifest even with no mime at all.
        assertEquals(
            CacheCoordinator.KIND_DASH,
            KeepIdentity.linkKindFor(null, "https://example.test/title/manifest.mpd", "url", 2_048L),
        )
    }

    @Test
    fun `linkKindFor with a file kind stays progressive even for a dash mime`() {
        assertEquals(
            KeepIdentity.KIND_PROGRESSIVE,
            KeepIdentity.linkKindFor("application/dash+xml", null, "file", null),
        )
        assertEquals(
            KeepIdentity.KIND_PROGRESSIVE,
            KeepIdentity.linkKindFor("application/dash+xml", null, null, 1_045_590_762L),
        )
        // A dash kind with a file-sized total is contradictory data — the
        // content is a file, so the device-file path wins.
        assertEquals(
            KeepIdentity.KIND_PROGRESSIVE,
            KeepIdentity.linkKindFor("application/dash+xml", null, "dash_manifest", 1_045_590_762L),
        )
    }

    @Test
    fun `manifestMimeTypeFor picks the dash downloader for a dash kind`() {
        assertEquals(
            "application/dash+xml",
            CacheCoordinator.manifestMimeTypeFor(CacheCoordinator.KIND_DASH),
        )
        assertEquals(
            "application/x-mpegURL",
            CacheCoordinator.manifestMimeTypeFor(CacheCoordinator.KIND_HLS),
        )
    }

    // ── 3 Dec 2026 (inventory 1-21): the serveUri HLS fallback ─────────
    //
    // serveUri hands the player the manifest URL for a completed HLS
    // keep. "Complete" is the Media3 index OR the durable Room row — the
    // index entry can be lost across a service restart while the row
    // still says COMPLETED. These pin the pure decision behind serveUri;
    // no test constructs an OfflineCacheEngine (its KeepTtlHolder needs
    // a DataStore-backed ServerSettingsRepository), so the helper carries
    // the behaviour.

    private fun hlsTask(
        handle: String,
        state: CacheTaskState,
        url: String = "https://raddstream.duckdns.org/api/v1/stream?id=$handle",
    ) = CacheTaskEntity(
        id = 1L,
        sourceKey = KeepIdentity.sourceKeyFor(handle),
        releaseId = KeepIdentity.KEEP_RELEASE_ID,
        linkKind = CacheCoordinator.KIND_HLS,
        currentUrl = url,
        resourceId = handle,
        state = state.name,
    )

    @Test
    fun `a completed HLS keep serves its manifest URL`() {
        val task = hlsTask("8012672", CacheTaskState.COMPLETED)
        assertEquals(
            "https://example.test/manifest.m3u8",
            hlsServeUrl(task, isComplete = true, manifestUrl = "https://example.test/manifest.m3u8", redirectorUrl = null),
        )
    }

    @Test
    fun `a row-completed HLS keep serves its own URL when the index entry is gone`() {
        // The Media3 index lost the entry across a service restart; the
        // Room row still says COMPLETED, so the keep still plays — through
        // the task's own URL, not a null.
        val task = hlsTask("8012672", CacheTaskState.COMPLETED)
        assertEquals(
            task.currentUrl,
            hlsServeUrl(task, isComplete = false, manifestUrl = null, redirectorUrl = null),
        )
    }

    @Test
    fun `a row-completed HLS keep prefers the rebuilt redirector over the stored URL`() {
        val task = hlsTask("8012672", CacheTaskState.COMPLETED)
        assertEquals(
            "https://raddstream.duckdns.org/api/v1/stream?id=8012672",
            hlsServeUrl(
                task,
                isComplete = false,
                manifestUrl = null,
                redirectorUrl = "https://raddstream.duckdns.org/api/v1/stream?id=8012672",
            ),
        )
    }

    @Test
    fun `an incomplete HLS keep with an unfinished row serves nothing`() {
        val task = hlsTask("8012672", CacheTaskState.LOADING)
        assertNull(
            hlsServeUrl(task, isComplete = false, manifestUrl = "https://example.test/manifest.m3u8", redirectorUrl = null),
        )
    }

    @Test
    fun `a progressive task never serves through the HLS helper`() {
        val task = newTask("HDL-9", id = 900L, state = CacheTaskState.COMPLETED, url = "https://example.test/file.mp4", downloaded = 1000, total = 1000)
        assertNull(
            hlsServeUrl(task, isComplete = true, manifestUrl = "https://example.test/manifest.m3u8", redirectorUrl = null),
        )
    }

    @Test
    fun `a blank manifest URL falls through to the next candidate`() {
        val task = hlsTask("8012672", CacheTaskState.COMPLETED)
        assertEquals(
            task.currentUrl,
            hlsServeUrl(task, isComplete = true, manifestUrl = "", redirectorUrl = null),
        )
        assertEquals(
            "https://raddstream.duckdns.org/api/v1/stream?id=8012672",
            hlsServeUrl(
                task,
                isComplete = true,
                manifestUrl = "",
                redirectorUrl = "https://raddstream.duckdns.org/api/v1/stream?id=8012672",
            ),
        )
    }

    // ── 9 Dec 2026 (G4): a completed DASH keep serves its manifest too ───
    //
    // The serve helper is kind-agnostic across the two manifest kinds: a
    // DASH keep plays through the .mpd URL the manager fetched, and the
    // shared cache serves its segments — the same branch as HLS.

    private fun dashTask(
        handle: String,
        state: CacheTaskState,
        url: String = "https://raddstream.duckdns.org/api/v1/stream?id=$handle",
    ) = CacheTaskEntity(
        id = 1L,
        sourceKey = KeepIdentity.sourceKeyFor(handle),
        releaseId = KeepIdentity.KEEP_RELEASE_ID,
        linkKind = CacheCoordinator.KIND_DASH,
        currentUrl = url,
        resourceId = handle,
        state = state.name,
    )

    @Test
    fun `a completed DASH keep serves its manifest URL`() {
        val task = dashTask("8012672", CacheTaskState.COMPLETED)
        assertEquals(
            "https://example.test/manifest.mpd",
            hlsServeUrl(task, isComplete = true, manifestUrl = "https://example.test/manifest.mpd", redirectorUrl = null),
        )
    }

    @Test
    fun `a row-completed DASH keep serves its own URL when the index entry is gone`() {
        val task = dashTask("8012672", CacheTaskState.COMPLETED)
        assertEquals(
            task.currentUrl,
            hlsServeUrl(task, isComplete = false, manifestUrl = null, redirectorUrl = null),
        )
    }

    @Test
    fun `an incomplete DASH keep with an unfinished row serves nothing`() {
        val task = dashTask("8012672", CacheTaskState.LOADING)
        assertNull(
            hlsServeUrl(task, isComplete = false, manifestUrl = "https://example.test/manifest.mpd", redirectorUrl = null),
        )
    }

    // ── (d) TTL / auto-delete fires against real store wiring ───────────────────

    @Test
    fun `an aged ephemeral keep is auto-deleted and its list row retired`() = runBlocking {
        val handle = "HDL-5"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED))
        w.taskDao.insertIfAbsent(newTask(handle, id = 200L, state = CacheTaskState.COMPLETED, url = "x", downloaded = 1000, total = 1000))
        w.fileDao.upsert(
            CacheFileEntity(
                fileId = sourceKey, sourceKey = sourceKey, taskId = 200L, path = "/private/$sourceKey",
                sizeBytes = 1000, origin = CacheOrigin.AUTO_PREVIEW.name, state = CacheTaskState.COMPLETED.name,
                isTemporary = false, isComplete = true, createdElapsedRealtime = 0L, lastAccessElapsedRealtime = 0L,
            )
        )
        val ttl = TtlHours.THREE
        val clock = FixedUptimeClock(ttl.millis + 1)
        val store = RoomCacheSweepStore(w.fileDao, w.taskDao, w.storage, Provider { ttl })

        val result = CacheSweeper(store, clock).sweep()

        assertEquals(listOf(sourceKey), result.expiredDeleted)
        assertTrue("the bytes were removed", w.fileDao.deleted.contains(sourceKey))
        assertEquals("the swept keep leaves the Downloads list", CacheTaskState.DELETED.name, w.taskDao.getById(200L)?.state)
        assertTrue(w.taskDao.listAllActive().isEmpty())
    }

    @Test
    fun `a keep still under a running task is deferred, not deleted`() = runBlocking {
        val handle = "HDL-6"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED))
        w.taskDao.insertIfAbsent(newTask(handle, id = 300L, state = CacheTaskState.LOADING, url = "x", downloaded = 10, total = 1000))
        w.fileDao.upsert(
            CacheFileEntity(
                fileId = sourceKey, sourceKey = sourceKey, taskId = 300L, path = "/private/$sourceKey",
                sizeBytes = 1000, origin = CacheOrigin.AUTO_PREVIEW.name, state = CacheTaskState.LOADING.name,
                isTemporary = true, isComplete = false, createdElapsedRealtime = 0L, lastAccessElapsedRealtime = 0L,
            )
        )
        val clock = FixedUptimeClock(TtlHours.THREE.millis + 1)
        val store = RoomCacheSweepStore(w.fileDao, w.taskDao, w.storage, Provider { TtlHours.THREE })

        val result = CacheSweeper(store, clock).sweep()

        assertEquals(1, result.deferredHeldByTasks)
        assertTrue(result.expiredDeleted.isEmpty())
        assertEquals(CacheTaskState.LOADING.name, w.taskDao.getById(300L)?.state)
    }

    // ── (e) the watch path: an opportunistic row, and the playhead that moves it ──

    @Test
    fun `watching a title creates an opportunistic row whose pass is bounded to the window`() = runBlocking {
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.WINDOW_FILLED))

        val outcome = w.repository.preview("HDL-7", "Work", 2000, resumable = true)
        val taskId = (outcome as KeepOutcome.Enqueued).taskId
        awaitState(w.taskDao, taskId, CacheTaskState.PAUSED)

        val row = w.taskDao.getById(taskId)!!
        assertEquals("watching is not keeping: the row is pre-emptible", CachePriority.AUTO_PREVIEW.name, row.priority)
        assertEquals("and it still ages out", CacheOrigin.AUTO_PREVIEW.name, row.origin)
        assertEquals("a preview fills the window ahead of the playhead, never the whole file",
            listOf(FetchMode.AUTO_PREVIEW_AHEAD), w.ahead.seenModes)
        assertEquals("a filled window parks instead of looping", CacheTaskState.PAUSED.name, row.state)
    }

    @Test
    fun `one playhead move buys exactly one more bounded pass`() = runBlocking {
        val handle = "HDL-8"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.WINDOW_FILLED, FetchOutcome.WINDOW_FILLED))
        val taskId = (w.repository.preview(handle, "Work", 2000, resumable = true) as KeepOutcome.Enqueued).taskId
        awaitState(w.taskDao, taskId, CacheTaskState.PAUSED)
        assertEquals(1, w.ahead.seenTasks.size)

        // Two callbacks before the loop turns over: the second must find the pass already launched.
        w.coordinator.onPlayheadAdvanced(sourceKey, 500L)
        w.coordinator.onPlayheadAdvanced(sourceKey, 900L)
        awaitPasses(w.ahead, 2)
        pump()

        assertEquals("a progressing playhead moves bytes, and does not double-stack them",
            2, w.ahead.seenTasks.size)
        assertEquals("every pass a preview starts stays bounded to the window",
            listOf(FetchMode.AUTO_PREVIEW_AHEAD, FetchMode.AUTO_PREVIEW_AHEAD), w.ahead.seenModes)
        assertEquals(CacheTaskState.PAUSED.name, w.taskDao.getById(taskId)?.state)
    }

    @Test
    fun `a playhead move on a finished row fetches nothing`() = runBlocking {
        val handle = "HDL-9"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED))
        val taskId = (w.repository.preview(handle, "Work", 2000, resumable = true) as KeepOutcome.Enqueued).taskId
        awaitState(w.taskDao, taskId, CacheTaskState.COMPLETED)
        val passes = w.ahead.seenTasks.size

        w.coordinator.onPlayheadAdvanced(sourceKey, 1000L)
        pump()

        assertEquals("a complete file is never re-fetched by a watching viewer", passes, w.ahead.seenTasks.size)
        assertEquals(CacheTaskState.COMPLETED.name, w.taskDao.getById(taskId)?.state)
    }

    @Test
    fun `mobile data refuses opportunistic bytes and never a viewer keep`() = runBlocking {
        val handle = "HDL-10"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED), network = NetworkClass.MOBILE)

        assertFalse("the seed-time question the player asks before writing a row", w.coordinator.mayPreview(1000L))

        val taskId = (w.repository.preview(handle, "Work", 2000, resumable = true) as KeepOutcome.Enqueued).taskId
        w.coordinator.onPlayheadAdvanced(sourceKey, 500L)
        pump()
        assertTrue("no preview bytes move on mobile data", w.ahead.seenTasks.isEmpty())
        assertEquals(CacheTaskState.QUEUED.name, w.taskDao.getById(taskId)?.state)

        // The same refusal must never fall on something the viewer actually asked for.
        val kept = w.repository.keep("HDL-11", "Work", 2000, resumable = true)
        awaitState(w.taskDao, (kept as KeepOutcome.Enqueued).taskId, CacheTaskState.COMPLETED)
        assertEquals("an explicit keep downloads on any network", 1, w.ahead.seenTasks.size)
        assertEquals(FetchMode.FULL_DOWNLOAD, w.ahead.seenModes.single())
    }

    @Test
    fun `a keep tapped while a preview is parked switches the very next pass to the full download`() = runBlocking {
        val handle = "HDL-12"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val w = wiring(
            coroutineContext,
            FakeAhead(FetchOutcome.WINDOW_FILLED, FetchOutcome.WINDOW_FILLED, FetchOutcome.COMPLETED),
        )
        val taskId = (w.repository.preview(handle, "Work", 2000, resumable = true) as KeepOutcome.Enqueued).taskId
        awaitState(w.taskDao, taskId, CacheTaskState.PAUSED)

        w.coordinator.keepNow(sourceKey)
        awaitState(w.taskDao, taskId, CacheTaskState.COMPLETED)

        assertEquals("the mode is re-read every pass, so the tap is honoured without waiting for a tick",
            listOf(FetchMode.AUTO_PREVIEW_AHEAD, FetchMode.FULL_DOWNLOAD, FetchMode.FULL_DOWNLOAD), w.ahead.seenModes)
        assertEquals("the tap adopts the row that already holds the bytes; it never seeds a second copy",
            1, w.taskDao.rows.size)
        assertEquals("and the row is no longer opportunistic",
            CachePriority.USER_REQUESTED.name, w.taskDao.getById(taskId)?.priority)
    }

    // ── (f) retention: what a tap pins, and what a preview may never touch ──────

    @Test
    fun `a preview is refused when it would evict what the viewer kept`() = runBlocking {
        val tight = FakeStorage(
            limits = StorageLimits(
                hardCeilingBytes = 10L * 1024 * 1024 * 1024,
                lowStorageFloorBytes = 5_000L,
                perFileMaxBytes = 10L * 1024 * 1024 * 1024,
            ),
            osFree = 1_000L,
            candidates = listOf(
                EvictionCandidate(
                    fileId = "someone-elses-preview", sizeBytes = 10_000L, origin = CacheOrigin.AUTO_PREVIEW,
                    lastAccessElapsedRealtime = 0L, watchCount = 0, referencedByRunningTask = false,
                    isTemporary = true, isComplete = false,
                )
            ),
        )
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED), storage = tight)

        // The gate answers EvictThenAdmit: enough could be freed, so only the caller's intent decides.
        assertTrue("an unrequested preview never deletes anything",
            w.repository.preview("HDL-13", "Work", 2000, resumable = true) is KeepOutcome.NoSpace)
        assertEquals("and an invisible refusal writes no row at all", 0, w.taskDao.rows.size)
        assertTrue("no bytes were planned away", tight.deleted.isEmpty())

        val kept = w.repository.keep("HDL-14", "Work", 2000, resumable = true)
        assertTrue("the same numbers admit an explicit ask — the eviction planner's ranking decides what goes",
            kept is KeepOutcome.Enqueued)
    }

    @Test
    fun `keepNow pins both the task and the file row, and an aged sweep then refuses`() = runBlocking {
        val handle = "HDL-15"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED))
        w.taskDao.insertIfAbsent(
            newTask(handle, id = 400L, state = CacheTaskState.COMPLETED, url = "x", downloaded = 1000, total = 1000)
                .copy(priority = CachePriority.AUTO_PREVIEW.name)
        )
        w.fileDao.upsert(
            CacheFileEntity(
                fileId = sourceKey, sourceKey = sourceKey, taskId = 400L, path = "/private/$sourceKey",
                sizeBytes = 1000, origin = CacheOrigin.AUTO_PREVIEW.name, state = CacheTaskState.COMPLETED.name,
                isTemporary = false, isComplete = true, createdElapsedRealtime = 0L, lastAccessElapsedRealtime = 0L,
            )
        )

        w.coordinator.keepNow(sourceKey)
        awaitState(w.taskDao, 400L, CacheTaskState.COMPLETED)

        assertEquals(CacheOrigin.USER_KEEP.name, w.taskDao.getBySourceKey(sourceKey)?.origin)
        assertEquals(
            "TtlPolicy rule 1 and the eviction list read the FILE row, so a pin that moved only the " +
                "task would be pinned in the list and aging on the shelf",
            CacheOrigin.USER_KEEP.name, w.fileDao.getById(sourceKey)?.origin,
        )

        val store = RoomCacheSweepStore(w.fileDao, w.taskDao, w.storage, Provider { TtlHours.THREE })
        val result = CacheSweeper(store, FixedUptimeClock(TtlHours.THREE.millis + 1)).sweep()

        assertTrue("a watched-and-kept title is never auto-deleted", result.expiredDeleted.isEmpty())
        assertTrue("its bytes stay on disk", w.fileDao.deleted.isEmpty())
        assertEquals(CacheTaskState.COMPLETED.name, w.taskDao.getById(400L)?.state)
    }

    @Test
    fun `a promotion moves the origin only - it never stamps a partial file complete`() = runBlocking {
        val handle = "HDL-16"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED))
        w.taskDao.insertIfAbsent(newTask(handle, id = 500L, state = CacheTaskState.LOADING, url = "x", downloaded = 10, total = 1000))
        val before = CacheFileEntity(
            fileId = sourceKey, sourceKey = sourceKey, taskId = 500L, path = "/private/$sourceKey",
            sizeBytes = 10, origin = CacheOrigin.AUTO_PREVIEW.name, state = CacheTaskState.LOADING.name,
            isTemporary = true, isComplete = false, createdElapsedRealtime = 0L, lastAccessElapsedRealtime = 0L,
        )
        w.fileDao.upsert(before)

        w.coordinator.keepNow(sourceKey)

        val after = w.fileDao.getById(sourceKey)!!
        assertEquals(CacheOrigin.USER_KEEP.name, after.origin)
        assertEquals("a retention word says nothing about completeness, so it may not change it", before.state, after.state)
        assertEquals(before.isComplete, after.isComplete)
        assertEquals(before.isTemporary, after.isTemporary)
        assertEquals(before.sizeBytes, after.sizeBytes)
    }

    // ── (g) retry backoff is honoured between engine ticks (audit sweep #18) ──────

    @Test
    fun `a transient failure holds the keep out of the next tick until its backoff elapses`() = runBlocking {
        val handle = "HDL-17"
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.RETRY_LATER))
        w.taskDao.insertIfAbsent(
            newTask(handle, id = 600L, state = CacheTaskState.QUEUED, url = "x", downloaded = 10, total = 1000)
        )

        // First tick: the row is ready (stamp 0), runs one pass, fails transiently, and the real
        // RetryPolicy stamps it with a future retry time. Sweep #17 fixed the display of exactly
        // this row: an unexhausted retry is parked in PAUSED awaiting its backoff, not shown FAILED.
        w.coordinator.tick()
        awaitPasses(w.ahead, 1)
        pump()
        val parked = w.taskDao.getById(600L)!!
        assertEquals(CacheTaskState.PAUSED.name, parked.state)
        assertTrue("a non-exhausted failure is stamped with a future backoff", parked.nextRetryAtElapsedRealtime > 0L)

        // The engine tick fires again at the SAME clock instant. Before the fix the scheduler read no
        // stamp and re-resolved the keep every three seconds forever; now the open window holds it
        // out, so the byte mover is not asked to run again.
        val passesAfterPark = w.ahead.seenTasks.size
        w.coordinator.tick()
        pump()
        assertEquals("a keep inside its backoff window is not re-run on the next tick",
            passesAfterPark, w.ahead.seenTasks.size)

        // Once the window elapses the same row is eligible again and the engine resumes it.
        w.clock.advanceTo(parked.nextRetryAtElapsedRealtime)
        w.coordinator.tick()
        awaitPasses(w.ahead, passesAfterPark + 1)
        assertTrue("past the backoff the eligible keep runs again", w.ahead.seenTasks.size > passesAfterPark)
    }

    // ── (h) a gated rung (402 from our redirector) is not an engine failure ───

    @Test
    fun `a gated auto-preview is dropped silently, never FAILED-marked`() = runBlocking {
        // Salaar (2026-11-12): the preview fetcher hit the quality gate's 402
        // on a rung this viewer cannot play. The row, its ledger, its file row
        // and its bytes must all disappear — and no FAILED chip may ever name it.
        val handle = "HDL-18"
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.GATED))
        val taskId = (w.repository.preview(handle, "Work", 2000, resumable = true) as KeepOutcome.Enqueued).taskId
        // Bytes already held under this identity, so the drop has something to delete.
        w.manifestDao.insertAll(listOf(ByteRangeManifestEntity(taskId = taskId, start = 0L, end = 400L, committedElapsedRealtime = 0L)))
        w.fileDao.upsert(
            CacheFileEntity(
                fileId = sourceKey, sourceKey = sourceKey, taskId = taskId, path = "/private/$sourceKey",
                sizeBytes = 400, origin = CacheOrigin.AUTO_PREVIEW.name, state = CacheTaskState.LOADING.name,
                isTemporary = true, isComplete = false, createdElapsedRealtime = 0L, lastAccessElapsedRealtime = 0L,
            )
        )

        awaitGone(w.taskDao, taskId)

        assertNull("the gated preview's row is dropped outright", w.taskDao.getById(taskId))
        assertTrue("its ledger goes with it", w.manifestDao.getForTask(taskId).isEmpty())
        assertTrue("its file row goes with it", w.fileDao.listByTask(taskId).isEmpty())
        assertTrue("its bytes go with it", w.storage.deleted.contains(sourceKey))
        assertTrue("nothing FAILED-marked survives a silent drop", w.taskDao.rows.values.none { it.state == CacheTaskState.FAILED.name })
    }

    @Test
    fun `a gated user keep parks with the gated reason, never FAILED`() = runBlocking {
        // The same 402 on a row the viewer explicitly asked to keep: the keep
        // stays, parked, with the stable reason — so a VIP upgrade can resume
        // it and the list can say why it waits, instead of showing an engine
        // failure for a rung the server refused.
        val handle = "HDL-19"
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.GATED))
        val taskId = (w.repository.keep(handle, "Work", 2000, resumable = true) as KeepOutcome.Enqueued).taskId

        awaitState(w.taskDao, taskId, CacheTaskState.PAUSED)

        val row = w.taskDao.getById(taskId)!!
        assertEquals(CacheTaskState.PAUSED.name, row.state)
        assertEquals("the park reason is the stable token, never UI text",
            CacheCoordinator.ERR_GATED, row.lastError)
        assertEquals("gated", row.lastError)
    }

    // ── Downloads review (Nov 2026): the 3-second re-drive loop ────────────────

    @Test
    fun `a gated keep is parked far out and the tick never re-drives it`() = runBlocking {
        val handle = "HDL-20"
        val ahead = FakeAhead(FetchOutcome.GATED)
        val w = wiring(coroutineContext, ahead)
        val taskId = (w.repository.keep(handle, "Work", 2000, resumable = true) as KeepOutcome.Enqueued).taskId

        awaitState(w.taskDao, taskId, CacheTaskState.PAUSED)
        val parked = w.taskDao.getById(taskId)!!
        assertEquals("a gated keep is stamped far-future, not 0",
            CacheCoordinator.PARKED_NEXT_RETRY_AT, parked.nextRetryAtElapsedRealtime)

        val passesAfterPark = ahead.seenTasks.size
        w.coordinator.tick()
        pump()
        assertEquals("a parked gated keep is not re-run on the next tick",
            passesAfterPark, ahead.seenTasks.size)

        // An explicit Resume clears the park and drives it again.
        w.repository.resume(taskId)
        awaitPasses(ahead, passesAfterPark + 1)
        assertTrue("resume re-drives the parked keep", ahead.seenTasks.size > passesAfterPark)
    }

    @Test
    fun `an exhausted failure is parked far out and only an explicit retry re-drives it`() = runBlocking {
        val handle = "HDL-21"
        val ahead = FakeAhead(FetchOutcome.RETRY_LATER)
        val w = wiring(coroutineContext, ahead)
        // One attempt short of exhaustion, so a single failing pass finishes it.
        w.taskDao.insertIfAbsent(
            newTask(handle, id = 610L, state = CacheTaskState.QUEUED, url = "x", downloaded = 10, total = 1000)
                .copy(attempt = RetryPolicy.MAX_ATTEMPTS - 1),
        )

        w.coordinator.tick()
        awaitPasses(ahead, 1)
        pump()
        val failed = w.taskDao.getById(610L)!!
        assertEquals(CacheTaskState.FAILED.name, failed.state)
        assertEquals("an exhausted failure is stamped far-future, not 0",
            CacheCoordinator.PARKED_NEXT_RETRY_AT, failed.nextRetryAtElapsedRealtime)

        w.coordinator.tick()
        pump()
        assertEquals("an exhausted keep is not re-run on the next tick", 1, ahead.seenTasks.size)

        w.repository.resume(610L)
        awaitPasses(ahead, 2)
        assertEquals("an explicit retry re-drives the exhausted keep", 2, ahead.seenTasks.size)
    }

    @Test
    fun `a manual retry after exhaustion never records an attempt above the max`() = runBlocking {
        val handle = "HDL-21b"
        val ahead = FakeAhead(FetchOutcome.RETRY_LATER)
        val w = wiring(coroutineContext, ahead)
        // One attempt short of exhaustion, so a single failing pass finishes it.
        w.taskDao.insertIfAbsent(
            newTask(handle, id = 611L, state = CacheTaskState.QUEUED, url = "x", downloaded = 10, total = 1000)
                .copy(attempt = RetryPolicy.MAX_ATTEMPTS - 1),
        )

        w.coordinator.tick()
        awaitPasses(ahead, 1)
        pump()
        val failed = w.taskDao.getById(611L)!!
        assertEquals(CacheTaskState.FAILED.name, failed.state)
        assertEquals("the automatic loop exhausts at the max",
            RetryPolicy.MAX_ATTEMPTS, failed.attempt)

        // A manual Retry re-drives the exhausted keep; its next failure must
        // record the max again, not MAX + 1 ("Attempt 7 of 6" on the device).
        w.repository.resume(611L)
        awaitPasses(ahead, 2)
        pump()
        val retried = w.taskDao.getById(611L)!!
        assertEquals(CacheTaskState.FAILED.name, retried.state)
        assertEquals("a manual retry after exhaustion never exceeds the max",
            RetryPolicy.MAX_ATTEMPTS, retried.attempt)

        // And again: repeated manual retries never drift the counter up.
        w.repository.resume(611L)
        awaitPasses(ahead, 3)
        pump()
        assertEquals("repeated manual retries never exceed the max",
            RetryPolicy.MAX_ATTEMPTS, w.taskDao.getById(611L)!!.attempt)
    }

    @Test
    fun `a user pause parks the keep and the tick leaves it alone until resume`() = runBlocking {
        val handle = "HDL-22"
        val ahead = FakeAhead(FetchOutcome.COMPLETED)
        val w = wiring(coroutineContext, ahead)
        val taskId = (w.repository.keep(handle, "Work", 2000, resumable = true) as KeepOutcome.Enqueued).taskId
        // Pause before the drive runs: the keep must never start behind the viewer's back.
        w.repository.pause(taskId)
        pump()

        val paused = w.taskDao.getById(taskId)!!
        assertEquals(CacheTaskState.PAUSED.name, paused.state)
        assertEquals(CacheCoordinator.ERR_USER_PAUSED, paused.lastError)
        assertEquals(CacheCoordinator.PARKED_NEXT_RETRY_AT, paused.nextRetryAtElapsedRealtime)

        w.coordinator.tick()
        pump()
        assertEquals("a user-paused keep is not started by the tick", 0, ahead.seenTasks.size)

        w.repository.resume(taskId)
        awaitState(w.taskDao, taskId, CacheTaskState.COMPLETED)
        assertEquals("resume drives the paused keep to completion", 1, ahead.seenTasks.size)
    }

    @Test
    fun `the tick samples a live rate from a running download`() = runBlocking {
        val handle = "HDL-23"
        val ahead = FakeAhead(FetchOutcome.COMPLETED)
        val gate = CompletableDeferred<FetchOutcome>()
        ahead.gate = gate
        val w = wiring(coroutineContext, ahead)
        val taskId = (w.repository.keep(handle, "Work", 2_000_000, resumable = true) as KeepOutcome.Enqueued).taskId

        awaitState(w.taskDao, taskId, CacheTaskState.LOADING)
        // First tick: nothing moved yet — calculating.
        w.coordinator.tick()
        assertEquals(0L, w.coordinator.liveRateBytesPerSec(taskId))

        // 3 MB land over 3 seconds of clock: the next tick reads 1 MB/s.
        w.taskDao.recordProgress(taskId, 3_000_000L, 3_000_000L, 2_000_000L, "", "x")
        w.clock.advance(3_000L)
        w.coordinator.tick()
        assertEquals(1_000_000L, w.coordinator.liveRateBytesPerSec(taskId))

        gate.complete(FetchOutcome.COMPLETED)
        awaitState(w.taskDao, taskId, CacheTaskState.COMPLETED)
    }

    @Test
    fun `keep plumbs the post id into the task row`() = runBlocking {
        val handle = "HDL-24"
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.COMPLETED))
        val taskId = (w.repository.keep(handle, "Work", 2000, resumable = true, postId = 101) as KeepOutcome.Enqueued).taskId

        assertEquals("the factory sees the post id", 101, w.factory.lastPostIdSeen)
        assertEquals("the task row carries the post id",
            101L, w.taskDao.getById(taskId)?.releaseId)
        awaitState(w.taskDao, taskId, CacheTaskState.COMPLETED)
    }

    // ── Pre-resolve better (2026-11-13) ────────────────────────────────────

    @Test
    fun `a first-seed preview drives in first-seed mode once, then in the full ahead mode`() = runBlocking {
        val w = wiring(coroutineContext, FakeAhead(FetchOutcome.WINDOW_FILLED, FetchOutcome.WINDOW_FILLED))
        val outcome = w.repository.preview("HDL-20", "Work", 2000, resumable = true, firstSeed = true)
        val taskId = (outcome as KeepOutcome.Enqueued).taskId
        awaitState(w.taskDao, taskId, CacheTaskState.PAUSED)

        assertEquals("the detail-open seed caps its first fill at the small window",
            listOf(FetchMode.AUTO_PREVIEW_FIRST_SEED), w.ahead.seenModes)

        // Play starts: the playhead moves, and the next pass takes the full window.
        w.coordinator.onPlayheadAdvanced(KeepIdentity.sourceKeyFor("HDL-20"), 0L)
        awaitPasses(w.ahead, 2)
        assertEquals("the cap is spent after the first fill — Play extends to 40 MiB",
            listOf(FetchMode.AUTO_PREVIEW_FIRST_SEED, FetchMode.AUTO_PREVIEW_AHEAD),
            w.ahead.seenModes)
    }

    @Test
    fun `cancelPreview drops an abandoned auto-preview and never a keep`() = runBlocking {
        val w = wiring(
            coroutineContext,
            FakeAhead(FetchOutcome.WINDOW_FILLED, FetchOutcome.COMPLETED),
        )
        val previewId = (w.repository.preview("HDL-21", "Work", 2000, resumable = true)
            as KeepOutcome.Enqueued).taskId
        awaitState(w.taskDao, previewId, CacheTaskState.PAUSED)
        val keepId = (w.repository.keep("HDL-22", "Work", 2000, resumable = true)
            as KeepOutcome.Enqueued).taskId
        awaitState(w.taskDao, keepId, CacheTaskState.COMPLETED)

        // The detail is left: the abandoned preview goes — row, bytes, ledger.
        w.coordinator.cancelPreview(KeepIdentity.sourceKeyFor("HDL-21"))
        assertNull(w.taskDao.getById(previewId))

        // A keep is a promise to the viewer: never touched, whatever its state.
        w.coordinator.cancelPreview(KeepIdentity.sourceKeyFor("HDL-22"))
        assertNotNull(w.taskDao.getById(keepId))

        // A missing key is a silent no-op, not a crash.
        w.coordinator.cancelPreview(KeepIdentity.sourceKeyFor("HDL-missing"))
    }

    /** Let the engine run until the row is gone (a silent drop has no terminal state to wait for). */
    private suspend fun awaitGone(dao: FakeTaskDao, id: Long) {
        var guard = 0
        while (dao.getById(id) != null && guard++ < MAX_EVENT_LOOP_PUMPS) yield()
    }

    private companion object {
        const val MAX_EVENT_LOOP_PUMPS = 500
    }
}
