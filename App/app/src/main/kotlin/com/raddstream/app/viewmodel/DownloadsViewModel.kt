package com.raddstream.app.viewmodel

import android.content.Context
import android.os.StatFs
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.cache.CacheCoordinator
import com.raddstream.app.data.cache.CacheOrigin
import com.raddstream.app.data.cache.CachePriority
import com.raddstream.app.data.cache.CacheTaskEntity
import com.raddstream.app.data.cache.CacheTaskState
import com.raddstream.app.data.cache.ConnectivityProbe
import com.raddstream.app.data.cache.KeepTtlHolder
import com.raddstream.app.data.cache.KeepsBudgetStatus
import com.raddstream.app.data.cache.NetworkClass
import com.raddstream.app.data.cache.OfflineCacheEngine
import com.raddstream.app.data.downloads.DOWNLOAD_STALL_AFTER_MS
import com.raddstream.app.data.downloads.DeviceDownload
import com.raddstream.app.data.downloads.DeviceDownloadState
import com.raddstream.app.data.downloads.DeviceDownloadsRepository
import com.raddstream.app.data.downloads.DeviceResumeOutcome
import com.raddstream.app.data.downloads.DownloadService
import com.raddstream.app.data.downloads.DownloadSpeed
import com.raddstream.app.data.downloads.SmartDownloadsRunner
import com.raddstream.app.data.downloads.isUnknownQualityLabel
import com.raddstream.app.data.local.WatchHistoryDao
import com.raddstream.app.data.local.WatchHistoryEntity
import com.raddstream.app.repository.CacheRepository
import com.raddstream.app.repository.CatalogRepository
import com.raddstream.app.repository.KeepOutcome
import dagger.hilt.android.lifecycle.HiltViewModel
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout

enum class KeepState { QUEUED, DOWNLOADING, PAUSED, READY, EXPIRING, NO_SPACE, FAILED, GATED, EXPIRED }

/**
 * Frame-audit D3/D5 (29 Nov 2026): the title a download row (and the
 * completion notice) may show. Some stored rows carry the quality label
 * ("Standard quality", "720p HD") as their title — a quality is not a
 * name — so the row read as a title and the notice announced "Download
 * complete: Standard quality." A title that IS the print label, a bare
 * quality word, or the blank-title fallback ("Video") is not a title at
 * all: the row shows "Untitled download" and the notice omits the name
 * instead of announcing a quality as a title. A real title passes
 * through untouched.
 */
internal fun displayDownloadTitle(title: String, printLabel: String): String {
    val clean = title.trim()
    if (clean.isEmpty()) return "Untitled download"
    if (clean.equals("Video", ignoreCase = true)) return "Untitled download"
    if (clean.equals(printLabel.trim(), ignoreCase = true)) return "Untitled download"
    if (QUALITY_ONLY_TITLE.matches(clean)) return "Untitled download"
    return clean
}

/** A whole title that is only a quality word ("720p HD", "Standard quality", "4K", "Standard"). */
internal val QUALITY_ONLY_TITLE: Regex = Regex(
    "^(?:\\d{3,4}p(?:\\s+(?:HD|HDR|SDR|UHD|FHD))?|(?:HD|SD|FHD|UHD|4K|8K)|" +
        "(?:Standard|High|Medium|Low|Best|Original)(?:\\s+quality)?|quality)$",
    RegexOption.IGNORE_CASE,
)

/**
 * 7 Dec 2026 (build 2817): a preview is silent by contract — the player
 * seeding bytes ahead of the playhead must never produce a Downloads row
 * for bytes nobody asked for. The engine's own comments say so in three
 * places, but nothing enforced it, so the Auto tap's preview keep showed
 * up as a phantom "Standard" row after a force-stop and relaunch. A
 * promoted keep is USER_REQUESTED, never AUTO_PREVIEW, so it still shows.
 * Extracted so the rule is unit-testable (see DownloadsRulesTest).
 */
internal fun shouldShowKeepRow(task: CacheTaskEntity): Boolean =
    task.priorityEnum != CachePriority.AUTO_PREVIEW

/**
 * One offline keep as the Downloads screen should render it, projected from the cache engine's
 * task rows. Bytes progress is real; the expiry is the engine's retention window applied, never a
 * locally invented timer. These files are playable **only inside this app**.
 */
data class KeptItem(
    val id: String,
    val title: String,
    val printLabel: String,
    val bytesDownloaded: Long,
    val bytesTotal: Long,
    val state: KeepState,
    val expiresAtMillis: Long?,
    /**
     * The opaque redirector handle this keep plays through — the same handle a stream route
     * takes, and the only address the player may be handed. Null when the engine never got one
     * (a task created before the keep was resolved, or one the server refused to name), which
     * is why [playable] checks it rather than trusting the state alone.
     */
    val streamHandle: String? = null,
    /**
     * The engine's opaque task key, so a tap can ask for this keep's own bytes without the screen
     * ever holding a URL or a host. No provenance and no locator — an identity inside this app.
     */
    val sourceKey: String = "",
    /**
     * Live transfer rate in bytes/second (0 while calculating or stalled, never a guess) — the
     * same rolling rate the device rows carry, so the keep row can show speed and ETA too.
     */
    val bytesPerSec: Long = 0L,
    /**
     * The catalog post id this keep belongs to (0 = unknown). The auto-delete sweep matches on
     * it, never on the title — two works sharing a title must never cross-delete each other.
     */
    val postId: Int = 0,
    /**
     * Why this keep failed, in viewer words (null when there is nothing specific to say). The
     * engine stores stable tokens; this is the mapped sentence, never the raw token.
     */
    val failureReason: String? = null,
    /**
     * D12: the engine's attempt counter for this task (0 = never recorded) —
     * the row names its attempt when it fails, so a retry is a counted try.
     */
    val attempt: Int = 0,
    /**
     * D11: true when this keep has been downloading with no byte movement
     * for longer than [DOWNLOAD_STALL_AFTER_MS] — the row says "Stalled",
     * not "calculating…". Computed in [toKeptItem] from the per-task
     * last-movement marks; false for every non-downloading state.
     */
    val stalled: Boolean = false,
    /**
     * D10: the catalog poster's URL when this keep's post is already in the
     * app's cache — the row paints real art instead of the initials tile.
     * Null when the post was never cached (the common case for a keep made
     * from a bare handle): the tile stands in, never a fetched poster.
     */
    val posterUrl: String? = null,
) {
    val progress: Float
        get() = if (bytesTotal > 0) (bytesDownloaded.toFloat() / bytesTotal.toFloat()).coerceIn(0f, 1f) else 0f

    /** Seconds until this keep finishes at the live rate, or null while calculating. */
    val etaSeconds: Long?
        get() = if (bytesPerSec > 0) {
            // 1-21: the total decides — a playlist-sized or unknown total
            // hides the ETA instead of reading "almost done" from the
            // first tick.
            DownloadSpeed.etaSeconds(bytesTotal.takeIf { it > 0 }, bytesDownloaded, bytesPerSec)
        } else {
            null
        }

    /**
     * Robo run 9: a keep whose engine task has a blank title and a "Rank #1"
     * print label (displayLabel's fallback when a rendition carries no quality
     * words) renders "Rank #1" twice on one card — once as the title (the
     * title-to-print-label fallback in toKeptItem) and once as the print
     * label — and two such keeps speak identically. The row paints the label
     * only when it says something the title does not already say.
     *
     * The title compared against is the one the row PAINTS (the caller
     * passes the display title): frame-audit D3 (29 Nov 2026) replaces a
     * title that is only the print label with "Untitled download", so
     * against the stored title the label would hide and the rank would
     * appear nowhere — against the painted title it is new information
     * and paints once.
     */
    internal fun shownPrintLabel(displayTitle: String = title): String? =
        printLabel.takeIf { it.isNotBlank() && it != displayTitle && !isUnknownQualityLabel(it) }

    /**
     * The row's spoken print label. The title rides along so two keeps that
     * share a rank label ("Rank #1") never speak identically — the painted
     * text stays the short label, the spoken line names the title too (the
     * run-6 printSpokenLabel pattern). Same display-title rule as
     * [shownPrintLabel]: the spoken title is the painted one, and a label
     * the row does not paint is not spoken either.
     */
    internal fun printLabelDescription(displayTitle: String = title): String =
        shownPrintLabel(displayTitle)?.let { "$displayTitle — $it" } ?: displayTitle

    /** Whole-file percent for the downloading line; null when the size was never learned. */
    val percent: Int?
        get() = if (bytesTotal > 0) (progress * 100).toInt().coerceIn(0, 100) else null

    /**
     * A row may be tapped to play only while bytes are on the device AND the engine has a
     * handle to play them through. An expiring keep is included deliberately: it is still
     * here, and the screen already says out loud how long it will be.
     */
    val playable: Boolean
        get() = !streamHandle.isNullOrBlank() &&
            (state == KeepState.READY || state == KeepState.EXPIRING)

    fun remainingMillis(now: Long): Long? = expiresAtMillis?.let { (it - now).coerceAtLeast(0) }
}

/**
 * What a tapped keep should do: play the bytes already on this device, play through the
 * redirector handle, or explain that neither is possible yet.
 */
sealed class KeepRoute {
    data class Local(val uri: String) : KeepRoute()
    data class Stream(val handle: String) : KeepRoute()
    object NothingPlayable : KeepRoute()
}

object KeepPlayback {
    /**
     * Local bytes win whenever the engine could serve them: a complete keep needs no network, no
     * resolver round-trip, and no live upstream, and the loopback server answers `Range` so seeking
     * stays cheap. [streamHandle] is the fallback for a keep whose file the engine cannot name —
     * a task written before the resolver ever saw it, or one whose bytes were swept since.
     */
    fun route(localUri: String?, streamHandle: String?, playable: Boolean): KeepRoute = when {
        !localUri.isNullOrBlank() -> KeepRoute.Local(localUri)
        playable && !streamHandle.isNullOrBlank() -> KeepRoute.Stream(streamHandle)
        else -> KeepRoute.NothingPlayable
    }
}

data class StorageInfo(val freeBytes: Long, val totalBytes: Long) {
    val usedBytes: Long get() = (totalBytes - freeBytes).coerceAtLeast(0)
    val usedFraction: Float get() = if (totalBytes > 0) usedBytes.toFloat() / totalBytes.toFloat() else 0f
    val lowSpace: Boolean get() = freeBytes in 1 until LOW_SPACE_BYTES

    companion object {
        const val LOW_SPACE_BYTES = 500_000_000L // warn under ~500 MB free
    }
}

data class DownloadsUiState(
    /** Public files in `Movies/RaddStream/`, owned by Android's DownloadManager. */
    val deviceDownloads: List<DeviceDownload> = emptyList(),
    /** In-app keeps from the cache engine — private storage, expiry-bound. */
    val items: List<KeptItem> = emptyList(),
    val storage: StorageInfo? = null,
    /**
     * C-5: where the user-keeps budget stands. The storage card warns once keeps reach
     * 75% of the 8 GB budget, so a viewer learns the least-watched saved video is removed
     * first when full — before it happens, not after.
     */
    val keepsBudget: KeepsBudgetStatus? = null,
    val isLoading: Boolean = true,
    val statusMessage: String? = null,
    /**
     * Data Saver mode (Dec 2026): the ids deferred to Wi-Fi — a download
     * the viewer asked for on mobile data while Wi-Fi-only is on. The row
     * says "Waiting for Wi-Fi" and offers "Download now" (tap-to-override).
     */
    val deferredDownloadIds: Set<String> = emptySet(),
    /** The notice names a sweep deletion that can still be undone (re-downloaded). */
    val canUndoSweep: Boolean = false,
    /** D13: true while a pull-to-refresh re-read is in flight — the spinner. */
    val isRefreshing: Boolean = false,
    /**
     * D13: a tick that changes on every refresh, so the pull-to-refresh
     * re-read always reaches the screen even when the lists themselves are
     * unchanged — a StateFlow does not re-emit an equal list.
     */
    val refreshTick: Long = 0L,
) {
    val hasAnything: Boolean get() = deviceDownloads.isNotEmpty() || items.isNotEmpty()

    /**
     * ONE list, one word: every download on this screen, whatever system
     * owns the copy. Files first — they are the foreground downloads the
     * viewer is watching — then the in-app keeps. Each row still carries
     * its own actions and its own one state word; the split the viewer
     * used to see ("Saved to this device" vs "In-app keeps") was two
     * systems' names, not two things the viewer asked for.
     */
    val allDownloads: List<DownloadRow>
        get() = deviceDownloads.map { DownloadRow.Device(it) } + items.map { DownloadRow.Keep(it) }
}

/** One row of the single Downloads list — the system that owns the copy is its detail, not its kind. */
sealed interface DownloadRow {
    data class Device(val download: DeviceDownload) : DownloadRow
    data class Keep(val item: KeptItem) : DownloadRow
}

@HiltViewModel
class DownloadsViewModel @Inject constructor(
    @ApplicationContext private val context: Context,
    private val cacheRepository: CacheRepository,
    private val catalogRepository: CatalogRepository,
    private val keepTtl: KeepTtlHolder,
    private val deviceDownloads: DeviceDownloadsRepository,
    private val cacheEngine: OfflineCacheEngine,
    private val watchHistoryDao: WatchHistoryDao,
    private val settingsRepository: ServerSettingsRepository,
    private val smartDownloads: SmartDownloadsRunner,
) : ViewModel() {

    private val _uiState = MutableStateFlow(DownloadsUiState())
    val uiState = _uiState.asStateFlow()

    private var autoDeleteWatched: Boolean = false

    /** The auto-delete sweep runs once per ViewModel lifetime, not on every list emission. */
    private var sweepDone = false

    /** The Smart Downloads catch-up pass runs once per ViewModel lifetime, like the sweep. */
    private var smartPassDone = false

    /** Keeps the last sweep deleted, so Undo can re-queue them (fresh download, bytes are gone). */
    private var lastSwept: List<KeptItem> = emptyList()

    /**
     * D15: ids of rows already finished when this ViewModel first saw
     * them — they complete silently; only a row that finishes WHILE the
     * screen is open announces itself.
     */
    private val knownReadyIds = mutableSetOf<String>()
    private var seededReady = false
    /**
     * DL-3 (7 Dec 2026): the two lists arrive on separate flows, and the
     * first noteReady call used to seed from whichever list had arrived
     * — so a row that was already finished before Downloads opened (a
     * completed file from an earlier session) announced "Download
     * complete." the moment the other list landed. The seed waits until
     * BOTH flows have emitted at least once; until then noteReady says
     * nothing at all.
     */
    private var seenTasksEmission = false
    private var seenDeviceEmission = false
    /**
     * DL-6 (7 Dec 2026): rows the viewer already removed, waiting for
     * their flow to confirm the deletion (id → removal time). The row
     * leaves the list the moment the tap lands; the flow's next emission
     * prunes the id once the row is really gone. A removal the engine
     * never confirms stops hiding after the window, so a failed delete
     * cannot hide a row forever — the row comes back instead.
     */
    private val pendingRemovedKeepIds = mutableMapOf<String, Long>()
    private val pendingRemovedDeviceIds = mutableMapOf<String, Long>()
    private val _completionEvents = MutableSharedFlow<String>(extraBufferCapacity = 8)
    /**
     * D15: one event per row that finishes while the screen is open — the
     * screen ticks the haptic once per event.
     */
    val completionEvents: SharedFlow<String> = _completionEvents.asSharedFlow()

    /** D11: per-task (bytes, last-movement time) for keeps — the stall clock. */
    private val keepProgressMarks = mutableMapOf<Long, Pair<Long, Long>>()

    /** D13: the last task rows seen, so a pull-to-refresh can re-project without waiting for the engine to emit. */
    private var lastTasks: List<CacheTaskEntity> = emptyList()

    init {
        viewModelScope.launch {
            settingsRepository.autoDeleteWatched.collect { autoDeleteWatched = it }
        }
        viewModelScope.launch {
            settingsRepository.smartDownloadsEnabled.collect { enabled ->
                if (enabled) runSmartDownloadsPass()
            }
        }
        viewModelScope.launch {
            _uiState.update { it.copy(storage = readStorage()) }
        }
        viewModelScope.launch {
            // C-5: the keeps-budget warning lives on the storage card — read it once here
            // (and again on every pull-to-refresh) so the screen warns before the budget
            // is hit, not after a keep is refused. A gate failure degrades to no warning,
            // never to a broken screen.
            runCatching { cacheRepository.keepsBudgetStatus() }.onSuccess { status ->
                _uiState.update { it.copy(keepsBudget = status) }
            }
        }
        viewModelScope.launch {
            // 1-23: a corrupt Room DB throws on the first query — degrade
            // to an empty list, never crash the launch.
            cacheRepository.tasksFlow()
                .catch { emit(emptyList()) }
                .collect { rows ->
                    lastTasks = rows
                    seenTasksEmission = true
                    val items = rows.mapNotNull(::toKeptItem)
                        .filterNot { isPendingRemoved(pendingRemovedKeepIds, it.id) }
                    prunePendingRemoved(pendingRemovedKeepIds, rows.map { it.id.toString() }.toSet())
                    _uiState.update { it.copy(items = items, isLoading = false) }
                    noteReady()
                    sweepWatched(items)
                }
        }
        viewModelScope.launch {
            deviceDownloads.downloads.collect { rows ->
                seenDeviceEmission = true
                val visible = rows.filterNot { isPendingRemoved(pendingRemovedDeviceIds, it.id) }
                prunePendingRemoved(pendingRemovedDeviceIds, rows.map { it.id }.toSet())
                _uiState.update { it.copy(deviceDownloads = visible, isLoading = false) }
                noteReady()
            }
        }
        // Data Saver mode (Dec 2026): the deferred-to-Wi-Fi set, so a
        // waiting row can say "Waiting for Wi-Fi" and offer "Download now".
        viewModelScope.launch {
            settingsRepository.deferredDownloads.collect { ids ->
                _uiState.update { it.copy(deferredDownloadIds = ids) }
            }
        }
    }

    /**
     * D13: a real refresh, not a spinner that lies — re-read storage,
     * re-project the last task rows (with fresh stall marks and rates),
     * and bump [DownloadsUiState.refreshTick] so the re-read reaches the
     * screen even when the lists are unchanged. No repo change: the engine
     * owns its rows; this screen only re-reads what it already holds.
     */
    fun refresh() {
        viewModelScope.launch {
            _uiState.update { it.copy(isRefreshing = true, storage = readStorage()) }
            runCatching { cacheRepository.keepsBudgetStatus() }.onSuccess { status ->
                _uiState.update { it.copy(keepsBudget = status) }
            }
            reprojectKeeps()
            _uiState.update {
                it.copy(isRefreshing = false, refreshTick = System.currentTimeMillis())
            }
            noteReady()
        }
    }

    /**
     * DL-6: re-project the last task rows (the same projection the flow
     * collect runs), honouring rows the viewer already removed. Used by
     * pull-to-refresh and by the cancel-failure path, where the row must
     * come back at once instead of waiting for the engine's next emission.
     */
    private fun reprojectKeeps() {
        val items = lastTasks.mapNotNull(::toKeptItem)
            .filterNot { isPendingRemoved(pendingRemovedKeepIds, it.id) }
        prunePendingRemoved(pendingRemovedKeepIds, lastTasks.map { it.id.toString() }.toSet())
        _uiState.update { it.copy(items = items) }
    }

    /**
     * DL-6: true while a removed row is still hidden, waiting for its flow
     * to confirm the deletion. An entry older than the window stops hiding
     * — the removal never landed, so the row comes back on the next
     * emission instead of staying hidden forever.
     */
    private fun isPendingRemoved(pending: MutableMap<String, Long>, id: String): Boolean {
        val addedAt = pending[id] ?: return false
        if (System.currentTimeMillis() - addedAt > PENDING_REMOVAL_WINDOW_MS) {
            pending.remove(id)
            return false
        }
        return true
    }

    /** DL-6: drop pending ids the fresh emission no longer carries — the deletion landed. */
    private fun prunePendingRemoved(pending: MutableMap<String, Long>, liveIds: Set<String>) {
        pending.keys.retainAll(liveIds)
    }

    /**
     * D15: announce a row that finishes while this screen is open. The
     * first sighting seeds the known set silently — a row that was already
     * finished when Downloads opened is not news. A finished row that
     * leaves the list is pruned, so re-adding it later announces again.
     * Each new finish emits one [completionEvents] event (the screen's
     * haptic tick) and names the title in the status line, which the live
     * region reads aloud.
     */
    private fun noteReady() {
        // DL-3: no seed, no announcement, until both lists have arrived —
        // seeding on one list alone announced rows that were already
        // finished before this screen opened ("Download complete." over a
        // list in which nothing finished while the screen was open).
        if (!seenTasksEmission || !seenDeviceEmission) return
        val state = _uiState.value
        val readyNow = state.items
            .filter { it.state == KeepState.READY || it.state == KeepState.EXPIRING }
            .map { "keep-${it.id}" } +
            state.deviceDownloads
                .filter { it.state == DeviceDownloadState.READY }
                .map { "device-${it.id}" }
        if (!seededReady) {
            knownReadyIds.addAll(readyNow)
            seededReady = true
            return
        }
        val newly = readyNow.filterNot { it in knownReadyIds }
        knownReadyIds.retainAll(readyNow.toSet())
        knownReadyIds.addAll(newly)
        if (newly.isEmpty()) return
        viewModelScope.launch {
            newly.forEach { id ->
                _completionEvents.emit(id)
                // Frame-audit D5: the notice names the title — but only a
                // real one. A row whose stored title is just its quality
                // label announces a plain "Download complete." instead of
                // "Download complete: Standard quality."
                val item = state.items.firstOrNull { "keep-${it.id}" == id }
                val download = state.deviceDownloads.firstOrNull { "device-${it.id}" == id }
                val rawTitle = item?.title ?: download?.title
                val printLabel = item?.printLabel ?: download?.printLabel ?: ""
                val title = rawTitle?.let { displayDownloadTitle(it, printLabel) }
                _uiState.update {
                    it.copy(
                        statusMessage = if (title != null && title != "Untitled download") {
                            "Download complete: $title."
                        } else {
                            "Download complete."
                        },
                    )
                }
            }
        }
    }

    /**
     * D11: the keep-side stall clock — true only while the engine says
     * LOADING and the byte count has not moved for longer than
     * [DOWNLOAD_STALL_AFTER_MS]. A task that is not loading clears its
     * mark, so a paused row never reads as stalled.
     */
    private fun isKeepStalled(task: CacheTaskEntity): Boolean {
        if (task.stateEnum != CacheTaskState.LOADING) {
            keepProgressMarks.remove(task.id)
            return false
        }
        val now = System.currentTimeMillis()
        val prev = keepProgressMarks[task.id]
        if (prev == null || prev.first != task.downloadedBytes) {
            keepProgressMarks[task.id] = task.downloadedBytes to now
            return false
        }
        return now - prev.second > DOWNLOAD_STALL_AFTER_MS
    }

    /**
     * "Free up space", from the storage card: re-read storage and say, in
     * one honest line, how much space this screen's downloads hold and how
     * to free it. There is no bulk-delete behind the button — a finished
     * title is removed with its own ×, never silently in bulk — so the
     * button explains instead of deleting.
     */
    fun freeUpSpace() {
        viewModelScope.launch {
            val downloadsBytes = _uiState.value.deviceDownloads.sumOf { it.bytesDownloaded } +
                _uiState.value.items.sumOf { it.bytesDownloaded }
            _uiState.update { it.copy(storage = readStorage(), statusMessage = freeUpSpaceMessage(downloadsBytes)) }
        }
    }

    fun clearStatus() {
        lastSwept = emptyList()
        _uiState.update { it.copy(statusMessage = null, canUndoSweep = false) }
    }

    /**
     * Real, cheap, and always meaningful: how much space is left on the app's primary storage.
     * Used for the storage warning + the "playable only in this app" explanation.
     */
    private fun readStorage(): StorageInfo? = try {
        val stat = StatFs(context.filesDir.absolutePath)
        StorageInfo(freeBytes = stat.availableBytes, totalBytes = stat.totalBytes)
    } catch (_: Exception) {
        null
    }

    // --- engine actions ---

    fun cancel(item: KeptItem) {
        val taskId = item.id.toLongOrNull() ?: return
        // DL-6: the tap registers at once — the row leaves the list now,
        // with a notice naming it, instead of waiting on the engine's
        // delete to reach the list (the device showed ~20–30 s of nothing).
        // A cancel that fails puts the row back at once (see below).
        acknowledgeRemoval(item.id, item.title, item.printLabel, isKeep = true)
        viewModelScope.launch {
            runCatching { cacheRepository.cancel(taskId) }
                .onFailure {
                    pendingRemovedKeepIds.remove(item.id)
                    reprojectKeeps()
                    _uiState.update { s -> s.copy(statusMessage = "Could not cancel that download.") }
                }
        }
    }

    /**
     * DL-6: hide the row now and name the removal in the notice, so the
     * viewer can tell the tap registered. The pending entry keeps the row
     * hidden until the flow confirms it is gone (or the window expires).
     */
    private fun acknowledgeRemoval(id: String, title: String, printLabel: String, isKeep: Boolean) {
        val pending = if (isKeep) pendingRemovedKeepIds else pendingRemovedDeviceIds
        pending[id] = System.currentTimeMillis()
        val message = removedDownloadMessage(title, printLabel)
        _uiState.update { s ->
            if (isKeep) {
                s.copy(items = s.items.filterNot { it.id == id }, statusMessage = message)
            } else {
                s.copy(deviceDownloads = s.deviceDownloads.filterNot { it.id == id }, statusMessage = message)
            }
        }
    }

    /**
     * Delete finished movies on their own, to free the space. Only a fully
     * downloaded keep (READY/EXPIRING) whose post id is in the watched set is
     * touched — a download still in flight is never deleted, and a series
     * keep never matches, because the watched set holds movie rows only.
     * Series episodes are deleted at the player instead, when the episode
     * ends (`PlayerViewModel.maybeAutoDeleteWatchedEpisode`): there the
     * identity is the episode's own cache key, so one watched episode can
     * never delete the rest of the season. The notice names what went, and
     * offers Undo — so the deletion is never silent and never final.
     *
     * Matched by post id, never by title: two works sharing a title (a
     * remake, a same-name series) must never cross-delete each other, and a
     * keep whose post id was never plumbed (0, legacy rows) is never swept.
     * Runs once per ViewModel lifetime: the old every-emission sweep could
     * delete a finished movie the moment Downloads opened, before the viewer
     * could replay it.
     */
    private fun sweepWatched(items: List<KeptItem>) {
        if (sweepDone || !autoDeleteWatched) return
        sweepDone = true
        viewModelScope.launch {
            val watched = runCatching { watchedPostIds(watchHistoryDao.findMovieRows()) }.getOrNull()
                ?: return@launch
            if (watched.isEmpty()) return@launch
            val finished = items.filter {
                (it.state == KeepState.READY || it.state == KeepState.EXPIRING) &&
                    it.postId > 0 && it.postId in watched
            }
            if (finished.isEmpty()) return@launch
            lastSwept = finished
            finished.forEach { item ->
                item.id.toLongOrNull()?.let { runCatching { cacheRepository.cancel(it) } }
            }
            _uiState.update { s ->
                s.copy(
                    statusMessage = if (finished.size == 1) {
                        "Deleted ${finished.first().title} — you finished watching it."
                    } else {
                        "Deleted ${finished.size} finished downloads."
                    },
                    canUndoSweep = true,
                )
            }
        }
    }

    /**
     * Smart Downloads (plan E2): the catch-up pass — once per ViewModel
     * lifetime, when the switch is on, fetch the next unwatched episode
     * of each followed series. One honest line when it starts something
     * or when a gate stops it; silent when there is nothing to download,
     * like the warm path. A pass that never ran (the switch is off) says
     * nothing at all.
     */
    private fun runSmartDownloadsPass() {
        if (smartPassDone) return
        smartPassDone = true
        viewModelScope.launch {
            val result = runCatching { smartDownloads.runCatchUp() }.getOrNull() ?: return@launch
            val message = when {
                result.enqueuedTitles.size == 1 ->
                    "Smart Downloads started downloading ${result.enqueuedTitles.first()}."
                result.enqueuedTitles.size > 1 ->
                    "Smart Downloads started downloading ${result.enqueuedTitles.size} episodes."
                result.skippedNoWifi ->
                    "Smart Downloads needs Wi-Fi — the next episode will download when you're back on Wi-Fi."
                result.skippedLowSpace ->
                    "Smart Downloads paused — not enough free space on this phone."
                // REA #5: the budget stopped at least one episode — the
                // pass still fetched what fit, so this line only shows
                // when nothing was enqueued at all.
                result.skippedOverCap ->
                    "Downloads For You is full. Delete a downloaded episode or raise the limit in Settings."
                else -> null
            } ?: return@launch
            _uiState.update { it.copy(statusMessage = message) }
        }
    }

    /**
     * Undo the last auto-delete sweep: re-queue each deleted keep from its
     * stored handle, so it downloads again from scratch — the bytes are
     * gone, and no Undo can pretend otherwise. A keep whose handle is gone
     * cannot come back, so it is skipped and the notice says what happened.
     */
    fun undoSweep() {
        val swept = lastSwept
        lastSwept = emptyList()
        _uiState.update { it.copy(statusMessage = null, canUndoSweep = false) }
        if (swept.isEmpty()) return
        viewModelScope.launch {
            var restored = 0
            swept.forEach { item ->
                val handle = item.streamHandle?.takeIf { it.isNotBlank() } ?: return@forEach
                val ok = runCatching {
                    cacheRepository.keep(
                        handle = handle,
                        title = item.title,
                        sizeBytes = item.bytesTotal.takeIf { it > 0 },
                        resumable = true,
                        printLabel = item.printLabel,
                        postId = item.postId,
                    )
                }.getOrNull()
                if (ok is KeepOutcome.Enqueued ||
                    ok is KeepOutcome.AlreadyKept
                ) {
                    restored++
                }
            }
            _uiState.update { s ->
                s.copy(
                    statusMessage = if (restored == swept.size) {
                        if (restored == 1) "Downloading ${swept.first().title} again." else "Downloading ${restored} titles again."
                    } else if (restored > 0) {
                        "Downloading $restored of ${swept.size} titles again — the rest could not be re-queued."
                    } else {
                        "Could not re-queue those downloads."
                    },
                )
            }
        }
    }

    fun retry(item: KeptItem) {
        val taskId = item.id.toLongOrNull() ?: return
        viewModelScope.launch {
            // DL-7: a Retry with no connection must say so at once — the
            // engine's resolve would only fail the same way, silently,
            // and the row would sit unchanged (the device showed exactly
            // that: no visible state, no message).
            if (ConnectivityProbe.current(context) == NetworkClass.NONE) {
                _uiState.update { s ->
                    s.copy(statusMessage = "No connection — check Wi-Fi/mobile data and retry.")
                }
                return@launch
            }
            runCatching { cacheRepository.resume(taskId) }
                .onFailure { _uiState.update { s -> s.copy(statusMessage = "Could not resume that download.") } }
        }
    }

    /** Pause a keep: its bytes stay on disk and the engine leaves it alone until Resume. */
    fun pause(item: KeptItem) {
        val taskId = item.id.toLongOrNull() ?: return
        viewModelScope.launch {
            runCatching { cacheRepository.pause(taskId) }
                .onFailure { _uiState.update { s -> s.copy(statusMessage = "Could not pause that download.") } }
        }
    }

    // --- public download service actions ---

    fun pauseDownload(item: DeviceDownload) {
        deviceDownloads.requestPause(item.id)
    }

    fun resumeDownload(item: DeviceDownload) {
        // DL-7: a Retry that starts nothing must say why — the old call
        // returned Unit, so an exhausted row (Attempt 6 of 6) and an
        // offline row both sat unchanged with no visible answer at all.
        viewModelScope.launch {
            if (ConnectivityProbe.current(context) == NetworkClass.NONE) {
                _uiState.update { s ->
                    s.copy(statusMessage = "No connection — check Wi-Fi/mobile data and retry.")
                }
                return@launch
            }
            when (deviceDownloads.requestResume(item.id)) {
                DeviceResumeOutcome.Exhausted ->
                    _uiState.update { s ->
                        s.copy(statusMessage = "No tries left — remove this download and try again.")
                    }
                DeviceResumeOutcome.ResolveFailed ->
                    _uiState.update { s ->
                        s.copy(statusMessage = "Couldn't reach the server just now — try again.")
                    }
                DeviceResumeOutcome.Started, DeviceResumeOutcome.NotResumable -> Unit
            }
        }
    }

    /**
     * Data Saver mode (Dec 2026): tap-to-override for a download deferred
     * to Wi-Fi. The service clears the deferral itself (ACTION_START_NOW)
     * so the in-memory mirror updates before the pump reads it — a
     * ViewModel-side clear would race the pump and the tap would look
     * dead. On mobile data this is the viewer's explicit choice to spend
     * data now, so no Wi-Fi check here.
     */
    fun downloadNow(item: DeviceDownload) {
        if (ConnectivityProbe.current(context) == NetworkClass.NONE) {
            _uiState.update { s ->
                s.copy(statusMessage = "No connection — check Wi-Fi/mobile data and retry.")
            }
            return
        }
        DownloadService.startNow(context, item.id)
    }

    fun removeDownload(item: DeviceDownload) {
        // DL-6: the tap registers at once — the row leaves the list now,
        // with a notice naming it. A device row that is still writing is
        // removed by the service; the pending entry keeps the row hidden
        // until the service confirms it is gone.
        acknowledgeRemoval(item.id, item.title, item.printLabel, isKeep = false)
        deviceDownloads.requestRemove(item.id)
    }

    /**
     * Project one engine task onto a list row. Every field is honest: the state comes straight from
     * the state machine, a pause is only labelled "no space" when the engine parked it for that
     * reason, and a finished ephemeral keep gets the retention window's own expiry stamp.
     *
     * Returns null for a row that must never render: DELETED is already filtered by the query,
     * and EXPIRED is never written by any code (the sweeper retires expired tasks straight to
     * DELETED), so a row in either state is a stale read, not a list entry.
     */
    private fun toKeptItem(task: CacheTaskEntity): KeptItem? {
        // A preview the viewer never asked for must never render a row
        // (see shouldShowKeepRow above).
        if (!shouldShowKeepRow(task)) return null
        val now = System.currentTimeMillis()
        val expiresAt = expiryFor(task)
        val state = when (task.stateEnum) {
            CacheTaskState.QUEUED -> KeepState.QUEUED
            CacheTaskState.LOADING -> KeepState.DOWNLOADING
            CacheTaskState.PAUSED ->
                when (task.lastError) {
                    CacheCoordinator.ERR_NO_SPACE -> KeepState.NO_SPACE
                    CacheCoordinator.ERR_GATED -> KeepState.GATED
                    else -> KeepState.PAUSED
                }
            CacheTaskState.COMPLETED ->
                if (expiresAt != null && expiresAt - now <= EXPIRING_SOON_MILLIS) KeepState.EXPIRING else KeepState.READY
            CacheTaskState.FAILED -> KeepState.FAILED
            // Frame-audit D4 (29 Nov 2026): an EXPIRED keep is TTL-aged
            // and pending deletion — but the file is STILL ON THE DEVICE
            // (CacheStateMachine NEEDS_FILE includes EXPIRED), so dropping
            // the row made the list disagree with the storage meter (rows
            // vanished while storage still read 2.9 GB). The row stays
            // visible as EXPIRED, not playable, with Delete. Only DELETED
            // — the file actually gone — drops the row.
            CacheTaskState.EXPIRED -> KeepState.EXPIRED
            CacheTaskState.DELETED -> return null
        }
        return KeptItem(
            id = task.id.toString(),
            // A title is a title: the print label is a quality, not a name,
            // and "Saved file" is a status, not a name either. Old rows whose
            // title was never stored fall back to the print label, then to
            // an honest untitled.
            title = task.title.ifBlank { task.printLabel.ifBlank { "Untitled download" } },
            printLabel = task.printLabel,
            bytesDownloaded = task.downloadedBytes,
            bytesTotal = task.totalSizeBytes,
            state = state,
            expiresAtMillis = expiresAt,
            streamHandle = task.resourceId?.takeIf { it.isNotBlank() },
            sourceKey = task.sourceKey,
            bytesPerSec = cacheRepository.liveRateBytesPerSec(task.id),
            // The task row's releaseId carries the catalog post id for a
            // keep (0 = unknown, never auto-deleted); see CacheSeeds.
            postId = task.releaseId.toInt().takeIf { it > 0 } ?: 0,
            failureReason = if (state == KeepState.FAILED) failureReasonFor(task.lastError) else null,
            attempt = task.attempt,
            stalled = isKeepStalled(task),
            // D10: real art only when the post is already cached — the
            // in-memory lookup never fetches, so an uncached post stays
            // on the initials tile instead of inventing a poster.
            posterUrl = task.releaseId.toInt().takeIf { it > 0 }
                ?.let { catalogRepository.cachedPost(it)?.posterUrl },
        )
    }

    /**
     * Resolve a tap. The engine answers from the file manifest, so a keep the sweep already
     * truncated — or one that never finished landing — has no local address and falls back to the
     * handle rather than opening a player on bytes that are not there.
     */
    suspend fun playRoute(item: KeptItem): KeepRoute {
        val complete = item.state == KeepState.READY || item.state == KeepState.EXPIRING
        val local = if (complete) {
            runCatching { cacheEngine.playableUriForSourceKey(item.sourceKey) }.getOrNull()
        } else {
            null
        }
        return KeepPlayback.route(local, item.streamHandle, item.playable)
    }

    private var warmJob: Job? = null
    private var lastWarmedHandle: String? = null

    /**
     * Batch C — warm a keep's stream handle in the background, on tap.
     *
     * Only the redirector path (`KeepRoute.Stream`) warms: a keep with
     * local bytes plays them with no network at all, and a local tap never
     * reaches this. Same shape and guard as
     * [LiveTvViewModel.warmChannel] — a metadata-only
     * `GET /api/v1/stream?redirect=0` that makes the server live-resolve
     * and bank the answer, so the player's redirector 302s from cache
     * instead of paying the resolve inside "Finding your video". It runs
     * in parallel with the navigation, never gates it, and a warm that
     * fails is silent.
     */
    fun warmStreamHandle(handle: String) {
        if (!shouldWarmHandle(handle, lastWarmedHandle)) return
        warmJob?.cancel()
        warmJob = viewModelScope.launch {
            val warmed = runCatching {
                withTimeout(30_000) { catalogRepository.resolveStream(handle) }
            }.isSuccess
            if (warmed) lastWarmedHandle = handle
        }
    }

    /** The row said Play and nothing behind it is playable any more — say so instead of idling. */
    fun reportUnplayable() {
        _uiState.update { it.copy(statusMessage = "That keep is no longer stored on this device.") }
    }

    /** The retention window's own expiry for a finished ephemeral keep; null for a permanent one. */
    private fun expiryFor(task: CacheTaskEntity): Long? {
        if (task.originEnum == CacheOrigin.USER_KEEP) return null
        if (task.stateEnum != CacheTaskState.COMPLETED) return null
        // Read live from [KeepTtlHolder] — the same source the sweep deletes against — so this row
        // cannot promise a minute the engine has no intention of honouring. A settings change lands
        // on the next task emission; nothing here owns a timer of its own.
        return task.createdAtWallClock + keepTtl.ttlHours().millis
    }

    companion object {
        const val EXPIRING_SOON_MILLIS = 60 * 60_000L // last hour before auto-delete reads "Expiring"
        /** DL-6: a removed row stays hidden this long without a confirming emission. */
        const val PENDING_REMOVAL_WINDOW_MS = 30_000L
    }
}

/**
 * The ids of finished works, from watch-history rows — the same
 * end-guard as the Continue Watching rail, matched by identity instead of by title
 * string. My List's "Unwatched first" sort uses this: two works sharing
 * a clean title (a remake, a same-name series) must never cross-mark
 * each other, and a series counts as watched when any episode of it is
 * finished, because every episode row carries the series' own post id.
 * Rows that cannot be routed to a work (`postId <= 0`) are not finished
 * works and drop out here. The Downloads auto-delete sweep uses this too:
 * a finished movie's keep is deleted by post id, never by title.
 */
fun watchedPostIds(rows: List<WatchHistoryEntity>): Set<Int> =
    rows.filter { it.durationMs > 0 && it.positionMs >= it.durationMs - WatchHistoryEntity.END_GUARD_MS }
        .map { it.postId }
        .filter { it > 0 }
        .toSet()

/**
 * The engine's stable failure token, in viewer words. A token with no
 * mapping renders nothing — the generic line stands alone rather than
 * leaking an internal token onto the screen.
 */
internal fun failureReasonFor(lastError: String?): String? = when (lastError) {
    "ephemeral_dead" -> "The source stopped responding."
    "no_fresh_url" -> "The link expired and could not be refreshed."
    "transient" -> "A network error interrupted the download."
    "sequential_failed" -> "The download could not be completed."
    else -> null
}

/**
 * Phase 4 (Downloads #5): the device side's stable failure kind, in viewer
 * words — the mirror of [failureReasonFor] for the keep side. Same shape:
 * an unknown or null kind renders nothing, so the generic status line
 * stands alone rather than leaking a raw code ("HTTP 404") or a wire
 * value ("Unexpected content type: text/html") onto the screen. Applied in
 * [DeviceDownloadsRepository.toUi]; the composable stays dumb and keeps
 * painting `failureReason` verbatim.
 */
internal fun deviceFailureReasonFor(errorKind: String?): String? = when (errorKind) {
    "link_expired" -> "This copy is no longer available. Retry to get a fresh link."
    "host_refused" -> "The host refused this download. Try another version."
    "rate_limited" -> "Too many requests at once. Wait a minute, then retry."
    "transfer_failed" -> "The connection dropped. Retry to resume where it stopped."
    "incomplete_file" -> "The download stopped before it finished."
    "save_failed" -> "Could not save the file on this device. Check storage and retry."
    // HLS-to-file (9 Dec 2026): the playlist is live, not finished — only a finished
    // video can be saved as a file. A retry re-checks the playlist; a stream that has
    // since finished saves then.
    "not_vod" -> "Only finished videos can be saved as a file — this stream is still live."
    else -> null
}

/** The "Free up space" line: the real bytes this screen's downloads hold, and the honest way to free them. */
internal fun freeUpSpaceMessage(downloadsBytes: Long): String =
    if (downloadsBytes > 0) {
        "Downloads here use ${formatDownloadSize(downloadsBytes)}. Remove a finished title with its × to free space."
    } else {
        "Nothing downloaded here yet — there is nothing to free up."
    }

/**
 * DL-6: the removal notice — it names the title the row carried, so the
 * viewer can tell which download went. An untitled row says only that a
 * download went, never "Removed Untitled download."
 */
internal fun removedDownloadMessage(title: String, printLabel: String): String {
    val clean = displayDownloadTitle(title, printLabel)
    return if (clean == "Untitled download") "Download removed." else "Removed $clean."
}

/** Decimal size words, the same units the rows use (1 GB = 1,000,000,000 bytes). */
internal fun formatDownloadSize(bytes: Long): String = when {
    bytes >= 1_000_000_000 -> "%.1f GB".format(bytes / 1_000_000_000.0)
    bytes >= 1_000_000 -> "%.0f MB".format(bytes / 1_000_000.0)
    else -> "%.0f KB".format(bytes / 1_000.0)
}
