package com.raddstream.app.repository

import com.raddstream.app.data.cache.AdmitDecision
import com.raddstream.app.data.cache.CacheCoordinator
import com.raddstream.app.data.cache.CacheOrigin
import com.raddstream.app.data.cache.CachePriority
import com.raddstream.app.data.cache.CacheTaskDao
import com.raddstream.app.data.cache.CacheTaskEntity
import com.raddstream.app.data.cache.CacheTaskState
import com.raddstream.app.data.cache.EvictionPlanner
import com.raddstream.app.data.cache.KeepSourceFactory
import com.raddstream.app.data.cache.KeepsBudgetStatus
import com.raddstream.app.data.cache.StorageGate
import com.raddstream.app.data.cache.UptimeClock
import com.raddstream.app.http.UrlHeaderRegistry
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.flow.Flow

/**
 * The one thing a caller asked to keep, and the honest verdict of the storage gate on it.
 *
 * The rule this type exists to enforce: a refusal is NEVER silently dropped. When the device
 * cannot absorb the file the caller gets [NoSpace] back and must say so out loud; a keep that
 * started gets [Enqueued]; tapping the same handle twice is [AlreadyKept], not a second download.
 */
sealed class KeepOutcome {
    /** A task row was inserted and the engine is driving it. */
    data class Enqueued(val taskId: Long) : KeepOutcome()

    /** This handle is already kept (or already downloading); nothing new started. */
    data class AlreadyKept(val taskId: Long) : KeepOutcome()

    /** The storage gate refused: free space is needed before a keep can start. */
    data class NoSpace(val requiredBytes: Long, val availableBytes: Long) : KeepOutcome()

    /** The handle could not be turned into one of our own redirector sources. */
    object Unavailable : KeepOutcome()
}

/**
 * The facade ViewModels talk to for offline keeps. It owns the enqueue decision — free-space
 * admission through [StorageGate]/[EvictionPlanner] and the retention origin that the existing
 * [com.raddstream.app.data.cache.TtlPolicy] ages out — and delegates every byte and every state
 * transition to [CacheCoordinator]. It invents no policy of its own.
 *
 * WHAT A KEEP IS HERE: priority [CachePriority.USER_REQUESTED] (an explicit ask downloads eagerly
 * and is never pre-empted by opportunistic preview work) with origin [CacheOrigin.AUTO_PREVIEW],
 * so it still ages out through the injected retention window after it finishes — exactly what the
 * owner asked for ("auto-delete after the configured window"), and deliberately NOT
 * [com.raddstream.app.data.cache.CacheCoordinator.keepNow], which would make it permanent.
 *
 * NO PROVENANCE LEAKS THROUGH: a keep is keyed by our own opaque handle. The only address ever
 * stored is [CacheTaskEntity.currentUrl], and the factory that produced it
 * ([KeepSourceFactory]) only ever builds our redirector. No site, hoster, or upstream URL is
 * accepted, stored, or returned here.
 */
@Singleton
class CacheRepository @Inject constructor(
    private val coordinator: CacheCoordinator,
    private val taskDao: CacheTaskDao,
    private val factory: KeepSourceFactory,
    private val storage: StorageGate,
    private val clock: UptimeClock,
) {

    /** Every keep that has not been auto-deleted or cancelled, newest first — the list UI feeds on. */
    fun tasksFlow(): Flow<List<CacheTaskEntity>> = taskDao.observeAllActive()

    /** A one-shot snapshot of the same list, for callers that are not observing. */
    suspend fun list(): List<CacheTaskEntity> = taskDao.listAllActive()

    /**
     * Keep one opaque handle for offline playback. Seeds it through our redirector, asks the
     * storage gate whether the device can absorb it, and only then inserts a task and hands it to
     * the engine. A refusal returns [KeepOutcome.NoSpace] instead of quietly doing nothing.
     *
     * The row this creates is NOT yet permanent: like a preview it is inserted with an
     * `AUTO_PREVIEW` origin and only [CachePriority.USER_REQUESTED] priority, and it is
     * [com.raddstream.app.data.cache.CacheCoordinator.keepNow] that moves both the task and its file
     * row to `USER_KEEP` — the origin [TtlPolicy] rule 1 refuses to delete and
     * [com.raddstream.app.data.cache.EvictionCandidate] refuses to evict. That is why
     * [com.raddstream.app.data.cache.OfflineCacheEngine.adopt] calls the two in one sequence: a
     * caller that enqueued through this method and never pinned would download a file the sweeper
     * ages out on schedule while the Downloads list calls it kept.
     */
    suspend fun keep(
        handle: String,
        title: String,
        sizeBytes: Long?,
        resumable: Boolean,
        printLabel: String = "",
        /**
         * The catalog post id this keep belongs to (0 = unknown). It rides
         * the seed into the task row so the Downloads auto-delete sweep can
         * match a finished movie by identity instead of by title string —
         * two works sharing a title must never cross-delete each other.
         * Legacy rows and player-adopted keeps without one stay 0 and are
         * never auto-deleted: unknown means keep, never guess.
         */
        postId: Int = 0,
    ): KeepOutcome = enqueue(
        handle = handle,
        title = title,
        sizeBytes = sizeBytes,
        resumable = resumable,
        printLabel = printLabel,
        priority = CachePriority.USER_REQUESTED,
        // An explicit ask may displace other work: that is what the viewer asked for, and the
        // eviction planner's own ranking decides what goes.
        mayEvictForAdmission = true,
        // The row is inserted AUTO_PREVIEW and promoted to USER_KEEP by keepNow right after
        // enqueue — so the admission check must already charge it against the keeps budget
        // (C-5), or a keep could be admitted that the budget would have refused.
        incomingOrigin = CacheOrigin.USER_KEEP,
        postId = postId,
    )

    /**
     * An automatic keep (Smart Downloads): the same priority as an
     * explicit keep — [CachePriority.USER_REQUESTED], so the scheduler
     * treats it as a real download and drives it eagerly — but it must
     * never evict something the viewer asked to keep in order to make
     * room for bytes nobody requested, so admission is `Admit` only and
     * an `EvictThenAdmit` answer is a refusal ([KeepOutcome.NoSpace]),
     * the `preview()` rule. A third combination, and the reason this is
     * a separate call rather than a flag on [keep]: the caller shows the
     * refusal out loud (Smart Downloads pauses on low space) instead of
     * the preview's invisibility.
     */
    suspend fun keepAuto(
        handle: String,
        title: String,
        sizeBytes: Long?,
        resumable: Boolean,
        printLabel: String = "",
        postId: Int = 0,
    ): KeepOutcome = enqueue(
        handle = handle,
        title = title,
        sizeBytes = sizeBytes,
        resumable = resumable,
        printLabel = printLabel,
        priority = CachePriority.USER_REQUESTED,
        mayEvictForAdmission = false,
        postId = postId,
    )

    /**
     * The player is watching [handle], so the engine would like bytes ahead of the playhead.
     *
     * Same row, same identity, two deliberate differences from [keep], and both are the reason this
     * is a separate call rather than a flag on it:
     *  - priority [CachePriority.AUTO_PREVIEW], which is what makes the work pre-emptible by a real
     *    keep and what the scheduler's network + budget gate applies to at all;
     *  - admission only ever [AdmitDecision.Admit]. A preview must never delete something the viewer
     *    asked to keep in order to make room for bytes nobody requested, so an `EvictThenAdmit`
     *    answer is a refusal here and a green light for [keep]. The caller shows nothing either way:
     *    an opportunistic pass that did not start is invisible by design, and the alternative —
     *    telling a viewer their watch failed for storage reasons — would be a gate dressed as an
     *    error message.
     *
     * An existing row is never downgraded: a task already enqueued as an explicit keep stays an
     * explicit keep no matter who asks next.
     *
     * Pre-resolve better (2026-11-13): [firstSeed] marks a detail-open first
     * seed, whose first fill is capped at the small window. The mark is
     * registered inside the enqueue, before the drive the enqueue starts,
     * so the first pass cannot race ahead of it — and a refused enqueue
     * returns before any mark is set, so a seed that never happened caps
     * nothing later.
     */
    suspend fun preview(
        handle: String,
        title: String,
        sizeBytes: Long?,
        resumable: Boolean,
        printLabel: String = "",
        firstSeed: Boolean = false,
    ): KeepOutcome = enqueue(
        handle = handle,
        title = title,
        sizeBytes = sizeBytes,
        resumable = resumable,
        printLabel = printLabel,
        priority = CachePriority.AUTO_PREVIEW,
        mayEvictForAdmission = false,
        firstSeed = firstSeed,
    )

    private suspend fun enqueue(
        handle: String,
        title: String,
        sizeBytes: Long?,
        resumable: Boolean,
        printLabel: String,
        priority: CachePriority,
        mayEvictForAdmission: Boolean,
        firstSeed: Boolean = false,
        postId: Int = 0,
        /** Origin the write will carry — a USER_KEEP also competes for the keeps budget. */
        incomingOrigin: CacheOrigin = CacheOrigin.AUTO_PREVIEW,
    ): KeepOutcome {
        val seed = factory.seedForKeep(handle, sizeBytes, resumable, postId) ?: return KeepOutcome.Unavailable
        // G1 (9 Dec 2026): the seed carries the per-URL headers the
        // server served for this link — register them against the
        // redirector URL before any fetch runs, so the keep manager, the
        // ahead buffer and the segment fetcher all send them. In-memory
        // only: a restart forgets them and the task fetches exactly as
        // before. Registered even when a row already exists (re-arm path
        // below), so a re-drive after the registry was cleared still
        // finds them.
        UrlHeaderRegistry.shared.register(seed.redirectUrl, seed.headers)

        val existing = taskDao.getBySourceKey(seed.sourceKey)
        if (existing != null && existing.stateEnum != CacheTaskState.DELETED) {
            // Already kept, or still downloading: re-arm the engine, never start a second copy.
            if (firstSeed) coordinator.setFirstSeedWindow(seed.sourceKey)
            coordinator.startTask(seed.sourceKey)
            return KeepOutcome.AlreadyKept(existing.id)
        }

        val osFree = storage.osFreeBytes()
        when (val decision = admitGate(seed.totalSizeBytes, incomingOrigin)) {
            is AdmitDecision.Admit -> Unit
            // `availableBytes` is the device's genuine free space, never the rule that
            // refused: the caller's sentence is "needs X, Y free", and a per-file cap or
            // a ceiling headroom is not free space.
            is AdmitDecision.RejectPerFileCap ->
                return KeepOutcome.NoSpace(decision.requestedBytes, osFree)
            is AdmitDecision.RejectTooBigForCeiling ->
                return KeepOutcome.NoSpace(decision.requestedBytes, osFree)
            is AdmitDecision.RejectKeepsBudgetExceeded ->
                return KeepOutcome.NoSpace(seed.totalSizeBytes, osFree)
            is AdmitDecision.RejectNoEvictableHeadroom ->
                return KeepOutcome.NoSpace(seed.totalSizeBytes, osFree)
            is AdmitDecision.EvictThenAdmit ->
                if (!mayEvictForAdmission) return KeepOutcome.NoSpace(seed.totalSizeBytes, osFree)
        }

        val entity = CacheTaskEntity(
            sourceKey = seed.sourceKey,
            releaseId = seed.releaseId,
            linkKind = seed.linkKind,
            currentUrl = seed.redirectUrl,
            resourceId = seed.handle,
            title = title.trim(),
            printLabel = printLabel.trim(),
            origin = CacheOrigin.AUTO_PREVIEW.name,
            priority = priority.name,
            state = CacheTaskState.QUEUED.name,
            totalSizeBytes = seed.totalSizeBytes,
            enqueueElapsedRealtime = clock.nowElapsedRealtime(),
            createdAtWallClock = System.currentTimeMillis(),
        )
        val insertedId = taskDao.insertIfAbsent(entity)
        val taskId = if (insertedId != -1L) insertedId
        else taskDao.getBySourceKey(seed.sourceKey)?.id ?: return KeepOutcome.Unavailable

        if (firstSeed) coordinator.setFirstSeedWindow(seed.sourceKey)
        coordinator.startTask(seed.sourceKey)
        return KeepOutcome.Enqueued(taskId)
    }

    /** Abandon a keep: the engine stops its job, drops its bytes, and removes it from the list. */
    suspend fun cancel(taskId: Long) = coordinator.cancelTask(taskId)

    /** Pause a keep the viewer stopped: bytes stay, the tick leaves it alone until Resume. */
    suspend fun pause(taskId: Long) = coordinator.pauseTask(taskId)

    /** Live transfer rate for one keep, or 0 while calculating or stalled. */
    fun liveRateBytesPerSec(taskId: Long): Long = coordinator.liveRateBytesPerSec(taskId)

    /** Re-drive a keep the engine parked (paused after a storage suspension or a retry backoff). */
    suspend fun resume(taskId: Long) {
        val task = taskDao.getById(taskId) ?: return
        coordinator.startTask(task.sourceKey)
    }

    /**
     * Run the pure [EvictionPlanner] admission against live device + workspace numbers. The engine's
     * own write-time gate re-checks every chunk; this is only the up-front "would a whole file ever
     * fit" question that lets us refuse a keep honestly BEFORE inserting a doomed row.
     */
    private suspend fun admitGate(requestedBytes: Long, incomingOrigin: CacheOrigin = CacheOrigin.AUTO_PREVIEW): AdmitDecision {
        val now = clock.nowElapsedRealtime()
        return EvictionPlanner.admit(
            requestedBytes = requestedBytes,
            currentUsedBytes = storage.workspaceUsedBytes(),
            osFreeBytes = storage.osFreeBytes(),
            limits = storage.limits(),
            candidates = storage.currentCandidates(now),
            nowElapsedRealtime = now,
            incomingOrigin = incomingOrigin,
        )
    }

    /** Where the user-keeps budget stands — the Downloads storage card warns from 75% full. */
    suspend fun keepsBudgetStatus(): KeepsBudgetStatus {
        val now = clock.nowElapsedRealtime()
        return EvictionPlanner.keepsBudgetStatus(storage.currentCandidates(now), storage.limits())
    }
}
