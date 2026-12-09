package com.raddstream.app.data.cache

import android.util.Log
import com.raddstream.app.di.CacheScope
import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.streamRedirectUrl
import com.raddstream.app.player.AdoptRequest
import com.raddstream.app.player.CacheSessionKey
import com.raddstream.app.player.CacheSnapshot
import com.raddstream.app.player.CacheState
import com.raddstream.app.player.KeepResult
import com.raddstream.app.player.PlayheadTick
import com.raddstream.app.player.PreviewRequest
import com.raddstream.app.player.ProgressiveCacheEngine
import com.raddstream.app.player.StoragePressure
import com.raddstream.app.repository.CacheRepository
import com.raddstream.app.repository.KeepOutcome
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.withContext
import java.io.File
import java.util.concurrent.ConcurrentHashMap

/**
 * The single implementation of the player's [ProgressiveCacheEngine] boundary, bridged onto the
 * real [CacheCoordinator] and [CacheRepository]. The player was already coded against this
 * interface; before this class existed [com.raddstream.app.player.CacheEngineHolder.engine] was
 * always null, so the "keep this" affordance could only ever say "unavailable". Assigning an
 * instance to the holder at app start is what makes play-while-downloading real.
 *
 * PROVENANCE: every session the player hands us is keyed by OUR OWN redirector address, which we
 * reduce to an opaque handle here ([KeepIdentity.handleFromRedirectorUrl]) and then to a task key
 * ([KeepIdentity.sourceKeyFor]). A non-redirector address simply has no task, so the engine reports
 * null rather than inventing progress or touching a foreign host.
 *
 * RETENTION: two classes, and this class is where they part. A rolling auto-preview copy keeps
 * its [CacheOrigin.AUTO_PREVIEW] origin and ages out on the window read through [KeepTtlHolder] —
 * read on every use rather than injected once as a frozen [TtlHours], because this class is a
 * `@Singleton` that outlives a settings change and would otherwise keep quoting the old window to
 * the player after the sweep had moved to the new one. A keep the viewer tapped in the player is
 * promoted by [CacheCoordinator.keepNow] to `USER_KEEP`, which [TtlPolicy] never auto-deletes, so
 * [adopt] reports no expiry for it (`ttlSeconds = null`, the same "null = permanent" convention
 * [com.raddstream.app.player.CacheSnapshot.previewExpiresAt] already carries).
 */
@Singleton
class OfflineCacheEngine @Inject constructor(
    private val coordinator: CacheCoordinator,
    private val repository: CacheRepository,
    private val taskDao: CacheTaskDao,
    private val fileDao: CacheFileDao,
    private val manifestDao: ByteRangeManifestDao,
    private val storage: StorageGate,
    private val keepTtl: KeepTtlHolder,
    @CacheScope private val scope: CoroutineScope,
    /**
     * R3: the Media3 bridge for HLS keeps. Null in tests and anywhere the
     * bridge is unavailable — then HLS keeps serve exactly as before
     * (which, without a file row, is not at all).
     */
    private val hlsKeepDownloader: HlsKeepDownloader? = null,
    /**
     * 3 Dec 2026 (inventory 1-21): the server address, so a completed HLS
     * keep whose Media3 index entry is gone can still be served through its
     * redirector URL, rebuilt from the task's own handle. Null in tests —
     * then the task row's own URL is the fallback.
     */
    private val apiProvider: ApiProvider? = null,
) : ProgressiveCacheEngine {

    private val observed = ConcurrentHashMap<String, StateFlow<CacheSnapshot?>>()

    /** Live loopback servers, one per kept work being served; guarded by a lock on the map. */
    private val proxies = LinkedHashMap<String, LocalMediaProxy>()

    /** Source keys whose live proxy serves a partial prefix, not the whole file. */
    private val partialProxies = mutableSetOf<String>()

    @Volatile
    private var lastFreeBytes: Long = Long.MAX_VALUE

    override fun observe(key: CacheSessionKey): StateFlow<CacheSnapshot?> {
        val sourceKey = key.sourceKeyOrNull() ?: return emptySnapshot()
        return observed.getOrPut(sourceKey) {
            taskDao.observeBySourceKey(sourceKey)
                .map { task -> refreshPressure(task); task?.toSnapshot() }
                .stateIn(scope, SharingStarted.WhileSubscribed(stopTimeoutMillis = 5_000L), null)
        }
    }

    override suspend fun adopt(request: AdoptRequest): KeepResult {
        val handle = KeepIdentity.handleFromRedirectorUrl(request.url) ?: return KeepResult.EngineNotWired
        val sourceKey = KeepIdentity.sourceKeyFor(handle)
        val outcome = repository.keep(
            handle = handle,
            title = request.title,
            sizeBytes = request.expectedTotalBytes,
            resumable = request.resumable,
            printLabel = request.printLabel,
            postId = request.postId,
        )
        when (outcome) {
            is KeepOutcome.NoSpace ->
                return KeepResult.StorageFull(requiredBytes = outcome.requiredBytes, availableBytes = outcome.availableBytes)
            KeepOutcome.Unavailable ->
                return KeepResult.Failed("This copy can't be kept on the connected server.")
            is KeepOutcome.Enqueued, is KeepOutcome.AlreadyKept -> Unit
        }
        // THE PIN. The row now exists — created just now, or already holding the bytes this viewer
        // has been watching — and keepNow is the handoff: it promotes task and file rows out of the
        // retention window and keeps driving from the committed ranges instead of from zero. Reading
        // the origin back from the row rather than from a flag is what keeps this answer and the
        // sweeper's decision the same fact.
        coordinator.keepNow(sourceKey)
        val task = taskDao.getBySourceKey(sourceKey)
            ?: return KeepResult.Failed("The keep could not be stored on this device.")
        return when {
            task.stateEnum == CacheTaskState.COMPLETED ->
                KeepResult.Stored(localHandle = task.sourceKey, playableOffline = hasCommittedFile(task.sourceKey))
            // Pinned by the tap above: no window, no auto-delete, so null and NOT a number. The
            // player renders null as "until you delete it" — reporting the live TTL here would
            // promise a delete the sweeper has been told never to run.
            task.originEnum == CacheOrigin.USER_KEEP -> KeepResult.OnlyPlayableInApp(
                reason = "Kept on this device until you delete it",
                ttlSeconds = null,
            )
            else -> KeepResult.OnlyPlayableInApp(
                reason = "Saved for offline playback in this app only",
                ttlSeconds = keepTtl.ttlHours().millis / 1000L,
            )
        }
    }

    /**
     * The viewer pressed play, so the engine would like bytes ahead of the playhead. Nothing about a
     * preview may surface: no result to show, no row in the Downloads list for bytes nobody asked
     * for, no eviction of a copy somebody did. Every one of those is why this returns Unit and why
     * the two refusals below happen BEFORE a row is written rather than after.
     */
    override suspend fun seedPreview(request: PreviewRequest) {
        val handle = KeepIdentity.handleFromRedirectorUrl(request.url) ?: return
        val totalBytes = request.expectedTotalBytes?.takeIf { it > 0L }
        // Unknown size is not "free": a preview pass of a stream whose length the catalog does not
        // know still pulls one bounded ahead-window, so that is the number the budget is asked about.
        // Guessing 0 would let a spent data budget buy a real download.
        val asksForBytes = totalBytes ?: AheadFetcher.DEFAULT_AHEAD_BYTES
        if (!coordinator.mayPreview(asksForBytes)) return
        // Pre-resolve better (2026-11-13): a first seed caps its first fill
        // at the small window. The flag rides into `repository.preview`,
        // which registers the cap inside the enqueue before the drive the
        // enqueue starts — never after it, so the first pass cannot race
        // ahead of the mark.
        repository.preview(
            handle = handle,
            // DL-4 (7 Dec 2026): the title rides along — the old hardcoded
            // blank is why every background keep row read "Untitled
            // download". A preview seeded without a title still falls back
            // honestly at the row; nothing here invents one.
            title = request.title,
            sizeBytes = totalBytes,
            resumable = request.resumable,
            printLabel = request.printLabel,
            firstSeed = request.firstSeed,
        )
    }

    override fun cancelPreview(key: CacheSessionKey) {
        // Fire-and-forget on the engine's own scope: the caller is usually
        // `ViewModel.onCleared`, where no coroutine scope survives, and the
        // work is a DAO lookup plus the coordinator's cancel — nothing the
        // caller needs to await. The coordinator itself refuses any row
        // that is not still an opportunistic auto-preview.
        scope.launch {
            key.sourceKeyOrNull()?.let { coordinator.cancelPreview(it) }
        }
    }

    override suspend fun cancelKeep(key: CacheSessionKey) {
        val sourceKey = key.sourceKeyOrNull() ?: return
        taskDao.getBySourceKey(sourceKey)?.let { coordinator.cancelTask(it.id) }
    }

    override suspend fun release(key: CacheSessionKey) {
        val sourceKey = key.sourceKeyOrNull() ?: return
        observed.remove(sourceKey)
        closeProxy(sourceKey)
    }

    override fun storagePressure(): StoragePressure = when {
        lastFreeBytes <= 0L -> StoragePressure.FULL
        lastFreeBytes < PRESSURE_NEAR_FULL_BYTES -> StoragePressure.NEAR_FULL
        else -> StoragePressure.OK
    }

    /**
     * For an already-stored file, hand the player a loopback URL it can open; null = nothing
     * complete.
     *
     * A committed cache file lives in the app's PRIVATE directory, so a `file://` URI only works
     * while this process is the reader — and it gives Media3 no Range protocol of its own. Serving
     * it through [LocalMediaProxy] puts the bytes behind a loopback HTTP server that answers
     * `Range` requests exactly like a CDN would, which is what `DefaultHttpDataSource` already
     * knows how to consume (and what makes a kept file seekable without copying it anywhere).
     *
     * One proxy per work, reused across seeks and episode restarts: binding a fresh socket on
     * every open would leak file descriptors for as long as the player keeps re-opening its
     * source. The map is bounded, because a device that has played many kept files must not
     * accumulate one listening socket per title for the life of the process.
     */
    override suspend fun playableUri(key: CacheSessionKey): String? =
        key.sourceKeyOrNull()?.let { serveUri(it) }

    /**
     * The same answer for a keep whose task identity the caller already holds, so the Downloads
     * screen never has to reconstruct a redirector URL it never stored.
     */
    suspend fun playableUriForSourceKey(sourceKey: String): String? =
        sourceKey.takeIf { it.isNotBlank() }?.let { serveUri(it) }

    /**
     * Serve one kept work to the player — complete when it is complete, and
     * up to its verified prefix when it is not.
     *
     * R3: a completed Media3 manifest keep (HLS or DASH) does not go through the loopback proxy
     * at all — there is no single file to serve. The player opens the
     * manifest URL the manager fetched, and the shared cache serves its
     * segments offline ([MediaDownloadCache.playbackFactory]). The URL
     * returned is the manager's own request URI, not the task row's
     * possibly re-resolved `currentUrl`: the cache keyed on the former.
     *
     * 9 Dec 2026 (G4): a DASH keep serves exactly like an HLS one — the
     * player opens the .mpd URL and Media3's cache serves the segments.
     * The play path already declares DASH from the bundle's protocol
     * (PlaybackMediaItemFactory), so nothing here needs to know the mime.
     *
     * Session 123 (SU-1): this used to answer null for anything but a
     * committed file, so a download interrupted by a dead server was
     * unplayable even though its bytes were on disk — the server going away
     * bricked the title. A partial progressive file now plays through the
     * same loopback proxy, capped at the manifest's contiguous prefix, so
     * the player sees EOF at the frontier instead of nothing at all. The
     * prefix is read at open time: bytes that land after the open are a
     * later open's prefix, never bytes served past what the manifest proved.
     */
    private suspend fun serveUri(sourceKey: String): String? {
        val task = taskDao.getBySourceKey(sourceKey)
        if (task != null && (task.linkKind == CacheCoordinator.KIND_HLS || task.linkKind == CacheCoordinator.KIND_DASH)) {
            val indexComplete = hlsKeepDownloader?.isComplete(sourceKey) == true
            val rowComplete = task.stateEnum == CacheTaskState.COMPLETED
            if (indexComplete || rowComplete) {
                return hlsServeUrl(
                    task = task,
                    isComplete = indexComplete,
                    manifestUrl = hlsKeepDownloader?.manifestUrlFor(sourceKey),
                    redirectorUrl = redirectorUrlFor(task.resourceId),
                )
            }
            // 3 Dec 2026 (inventory 1-21): name the failing condition, so
            // the next device test can say whether the Media3 index lost
            // the entry or the Room row never reached COMPLETED — a bare
            // null cannot. (Progressive keeps take the file path below
            // without logging: that is their normal route, not a failure.)
            Log.d(TAG, "Manifest keep not servable: kind=${task.linkKind}, indexComplete=$indexComplete, rowComplete=$rowComplete")
        }
        val files = fileDao.getBySourceKey(sourceKey)
        return when (val choice = selectServeFile(files)) {
            is ServeFileChoice.Complete -> {
                val file = File(choice.file.path)
                if (!file.isFile || file.length() <= 0L) {
                    closeProxy(sourceKey)
                    null
                } else {
                    withContext(Dispatchers.IO) {
                        proxyFor(sourceKey, file, prefixProvider = { file.length() }, isPartial = false).baseHttpUrl
                    }
                }
            }
            is ServeFileChoice.Partial -> {
                val file = File(choice.file.path)
                if (!file.isFile || file.length() <= 0L) {
                    closeProxy(sourceKey)
                    null
                } else {
                    // The manifest is the only witness to which bytes are
                    // really on disk; the proxy caps every range at it, so a
                    // pre-allocated tail of zeros never reaches the player
                    // as if it were media.
                    val prefix = manifestDao.contiguousPrefix(choice.taskId)
                    if (prefix <= 0L) {
                        closeProxy(sourceKey)
                        null
                    } else {
                        withContext(Dispatchers.IO) {
                            proxyFor(sourceKey, file, prefixProvider = { prefix }, isPartial = true).baseHttpUrl
                        }
                    }
                }
            }
            ServeFileChoice.None -> null
        }
    }

    /**
     * Our own redirector address for a keep's handle, rebuilt from the
     * task's stored identity — the same address the manager fetched, so
     * the shared cache hits it. Null when there is no handle, no server
     * address, or the rebuild does not name our stream route. (The
     * [CacheSeeds.refreshUrl] shape, for a task that already exists.)
     */
    private suspend fun redirectorUrlFor(handle: String?): String? {
        val clean = handle?.trim()?.takeIf { it.isNotEmpty() } ?: return null
        val baseUrl = runCatching { apiProvider?.currentBaseUrl() }.getOrNull() ?: return null
        return streamRedirectUrl(baseUrl, clean).takeIf { it.contains("/api/v1/stream") }
    }

    private fun proxyFor(
        sourceKey: String,
        file: File,
        prefixProvider: () -> Long,
        isPartial: Boolean,
    ): LocalMediaProxy = synchronized(proxies) {
        val cached = proxies[sourceKey]
        if (cached != null && (sourceKey in partialProxies) == isPartial) return cached
        if (cached != null) {
            // The file finished (or regressed) since this proxy opened: the
            // old prefix is a lie now, so the socket goes and a fresh one
            // opens rather than serving EOF at a frontier that moved.
            proxies.remove(sourceKey)?.close()
            partialProxies.remove(sourceKey)
        }
        val fresh = LocalMediaProxy(
            file = file,
            // A committed file is complete, so the verified prefix is the whole file. The
            // provider is read per request, so a sweep that truncates the file is answered
            // honestly (416) instead of serving bytes that no longer exist. A partial
            // file's provider is the prefix captured at open time (see serveUri).
            prefixProvider = prefixProvider,
            contentType = contentTypeFor(file),
        )
        proxies[sourceKey] = fresh
        if (isPartial) partialProxies.add(sourceKey)
        while (proxies.size > MAX_LIVE_PROXIES) {
            val eldest = proxies.keys.firstOrNull { it != sourceKey } ?: break
            proxies.remove(eldest)?.close()
            partialProxies.remove(eldest)
        }
        fresh
    }

    private fun closeProxy(sourceKey: String) {
        synchronized(proxies) { proxies.remove(sourceKey) }?.close()
        synchronized(proxies) { partialProxies.remove(sourceKey) }
    }

    private fun contentTypeFor(file: File): String = when (file.extension.lowercase()) {
        "mp4", "m4v" -> "video/mp4"
        "mkv" -> "video/x-matroska"
        "webm" -> "video/webm"
        "ts" -> "video/mp2t"
        "m3u8" -> "application/vnd.apple.mpegurl"
        "mp3" -> "audio/mpeg"
        "m4a" -> "audio/mp4"
        else -> "application/octet-stream"
    }

    /**
     * Feed the player's current position (in time) into the engine as an absolute byte offset, so
     * an opportunistic preview pass buffers ahead of the playhead. Only a redirector address with a
     * known total size maps to a byte; everything else is a no-op, never a guess.
     */
    suspend fun pumpPlayhead(tick: PlayheadTick) {
        val handle = KeepIdentity.handleFromRedirectorUrl(tick.url) ?: return
        val task = taskDao.getBySourceKey(KeepIdentity.sourceKeyFor(handle)) ?: return
        if (task.totalSizeBytes <= 0L || tick.durationMs <= 0L) return
        val byte = CoverageMapping.simple(task.totalSizeBytes, tick.durationMs / 1000.0)
            .fileByteAt(tick.positionMs / 1000.0)
        coordinator.onPlayheadAdvanced(task.sourceKey, byte)
    }

    private suspend fun refreshPressure(task: CacheTaskEntity?) {
        task ?: return
        lastFreeBytes = runCatching { storage.osFreeBytes() }.getOrDefault(lastFreeBytes)
    }

    private suspend fun hasCommittedFile(sourceKey: String): Boolean =
        fileDao.getBySourceKey(sourceKey).any { it.isComplete && !it.isTemporary } ||
            // R3: a completed Media3 manifest keep (HLS, and DASH since G4)
            // has no file row — its bytes live in the shared cache — but it
            // is committed all the same.
            (hlsKeepDownloader?.isComplete(sourceKey) == true)

    private fun CacheSessionKey.sourceKeyOrNull(): String? =
        KeepIdentity.handleFromRedirectorUrl(url)?.let { KeepIdentity.sourceKeyFor(it) }

    private fun emptySnapshot(): StateFlow<CacheSnapshot?> = MutableStateFlow<CacheSnapshot?>(null)

    private fun CacheTaskEntity.toSnapshot(): CacheSnapshot {
        // The projected expiry uses the window live *now*, which is exactly what [TtlPolicy] will
        // apply on the next sweep — the policy ages a file against the current setting, not against
        // the one in force when the bytes landed. Two different numbers in these two places would be
        // a row that promises a delete that never happens, or the reverse.
        val expires = if (originEnum == CacheOrigin.USER_KEEP) null else createdAtWallClock + keepTtl.ttlHours().millis
        val pausedForSpace = stateEnum == CacheTaskState.PAUSED && lastError == CacheCoordinator.ERR_NO_SPACE
        val state = when (stateEnum) {
            CacheTaskState.QUEUED, CacheTaskState.LOADING -> CacheState.KEEPING
            CacheTaskState.PAUSED -> if (pausedForSpace) CacheState.STORAGE_FULL else CacheState.INTERRUPTED
            CacheTaskState.COMPLETED -> CacheState.APP_PRIVATE_ONLY
            CacheTaskState.FAILED -> CacheState.FAILED
            CacheTaskState.EXPIRED -> CacheState.EXPIRED
            CacheTaskState.DELETED -> CacheState.EXPIRED
        }
        return CacheSnapshot(
            bytesSaved = downloadedBytes,
            totalBytes = totalSizeBytes.takeIf { it > 0 },
            // The live rolling rate the coordinator samples every tick —
            // the player's keep chip renders it, so it was mute (0) until now.
            bytesPerSec = coordinator.liveRateBytesPerSec(id),
            isEstimate = false,
            resumable = true,
            previewExpiresAt = expires,
            state = state,
        )
    }

    companion object {
        private const val TAG = "OfflineCacheEngine"

        private const val PRESSURE_NEAR_FULL_BYTES = 1L * 1024 * 1024 * 1024

        /** Loopback servers kept alive at once; the player opens one work at a time. */
        private const val MAX_LIVE_PROXIES = 4
    }
}

/**
 * The address a manifest keep plays through (3 Dec 2026, inventory 1-21),
 * pure so a unit test pins it without a DownloadManager. A completed HLS
 * or DASH keep serves its manifest URL: the manager's request URI when the index
 * still has it, else the redirector URL rebuilt from the task's own
 * handle, else the task row's own URL. "Complete" is the Media3 index OR
 * the durable Room row — the index entry can be lost across a service
 * restart while the row still says COMPLETED, and a keep that finished is
 * still a keep. A blank address is no address: the next candidate is
 * tried instead of opening the player on an empty string.
 *
 * 9 Dec 2026 (G4): the helper is kind-agnostic across the two manifest
 * kinds — the name still says HLS because the tests and the serve path
 * already call it that, but a DASH task takes the identical branch.
 */
internal fun hlsServeUrl(
    task: CacheTaskEntity,
    isComplete: Boolean,
    manifestUrl: String?,
    redirectorUrl: String?,
): String? {
    if (task.linkKind != CacheCoordinator.KIND_HLS && task.linkKind != CacheCoordinator.KIND_DASH) return null
    if (!isComplete && task.stateEnum != CacheTaskState.COMPLETED) return null
    return manifestUrl?.takeIf { it.isNotBlank() }
        ?: redirectorUrl?.takeIf { it.isNotBlank() }
        ?: task.currentUrl.takeIf { it.isNotBlank() }
}

/** What [OfflineCacheEngine] may serve for one source key. */
sealed interface ServeFileChoice {
    /** A committed file: the whole file is verified. */
    data class Complete(val file: CacheFileEntity) : ServeFileChoice
    /** A partial progressive file: only the verified contiguous prefix is served. */
    data class Partial(val file: CacheFileEntity, val taskId: Long) : ServeFileChoice
    /** Nothing servable. */
    data object None : ServeFileChoice
}

/** Progressive containers whose prefix a player can open mid-file. */
private val PARTIAL_SERVABLE_EXTENSIONS = setOf("mp4", "m4v", "mkv", "webm", "ts", "mp3", "m4a")

/**
 * Pure choice of what to serve for one source key — the SU-1 rule, kept
 * testable without Room.
 *
 * A complete committed file wins. Otherwise a partial temp file may still
 * play up to its verified prefix — that is what a dead server leaves behind,
 * and answering null for it is what bricked playback when the server went
 * away. Only progressive media qualifies: a truncated .m3u8 playlist is a
 * broken index, not a playable prefix, so HLS keeps still wait for
 * completion. A partial without a task id cannot prove its prefix, so it
 * serves nothing rather than bytes nobody verified. A row marked complete
 * while still temporary is trusted by neither branch: only a committed
 * (non-temp) row may claim the whole file.
 */
internal fun selectServeFile(files: List<CacheFileEntity>): ServeFileChoice {
    files.firstOrNull { it.isComplete && !it.isTemporary }
        ?.let { return ServeFileChoice.Complete(it) }
    val partial = files.filter { it.isTemporary && !it.isComplete }
        .filter { it.taskId != null }
        .filter { it.path.substringAfterLast('.', "").lowercase() in PARTIAL_SERVABLE_EXTENSIONS }
        .maxByOrNull { it.sizeBytes }
        ?: return ServeFileChoice.None
    return ServeFileChoice.Partial(partial, partial.taskId!!)
}
