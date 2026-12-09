package com.raddstream.app.data.downloads

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.StatFs
import android.os.SystemClock
import androidx.core.content.ContextCompat
import com.google.gson.Gson
import com.raddstream.app.data.CrashRecorder
import com.raddstream.app.data.cache.CacheCoordinator
import com.raddstream.app.data.cache.KeepIdentity
import com.raddstream.app.data.cache.MegaProxyHolder
import com.raddstream.app.data.cache.MegaStartError
import com.raddstream.app.data.cache.RetryPolicy
import com.raddstream.app.http.UrlHeaderRegistry
import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.buildRaddGson
import com.raddstream.app.network.downloadRedirectUrl
import com.raddstream.app.network.models.StreamResponse
import com.raddstream.app.network.withVipPass
import com.raddstream.app.sync.SyncAccountRepository
import com.raddstream.app.viewmodel.deviceFailureReasonFor
import dagger.hilt.android.qualifiers.ApplicationContext
import java.io.File
import java.util.Locale
import java.util.UUID
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext

/**
 * The six states a public download can be in. PARTIAL is a download that
 * ended with some segments done and some missing after all retries (R3):
 * the bytes and the segment journal are kept, the file is NEVER marked
 * READY, and a Resume retries only the missing segments.
 */
enum class DeviceDownloadState { QUEUED, DOWNLOADING, PAUSED, READY, FAILED, PARTIAL }

/**
 * Stable failure kinds for device downloads (Phase 4, Downloads #5). The
 * kind is what the row's viewer sentence is mapped from; the stored
 * free-text `error` is a diagnostic only and is never displayed. One
 * spelling, in one place, so a typo cannot silently unmap a failure.
 */
object DeviceDownloadErrorKind {
    const val LINK_EXPIRED = "link_expired"
    const val HOST_REFUSED = "host_refused"
    const val RATE_LIMITED = "rate_limited"
    const val TRANSFER_FAILED = "transfer_failed"
    const val INCOMPLETE_FILE = "incomplete_file"
    const val SAVE_FAILED = "save_failed"
    /**
     * HLS-to-file (9 Dec 2026): the playlist is live, not finished — only a VOD playlist
     * can be saved as a file, so the transfer refuses before any segment moves.
     */
    const val NOT_VOD = "not_vod"
}

/**
 * Screenshot pass 2 (30 Nov 2026): why a download sits PAUSED. A row that
 * stopped at 1% with no reason reads as broken — the viewer cannot tell a
 * tap from a death. `user` is a tap on Pause (in-app button, swipe, or the
 * notification action); `stopped` is the job dying on its own (the service
 * destroyed, the app killed, the coroutine cancelled for any other reason).
 * One spelling, in one place, like [DeviceDownloadErrorKind]. Old persisted
 * rows carry null and the row keeps the generic line — an unknown cause is
 * never invented.
 */
object DeviceDownloadPauseKind {
    const val USER = "user"
    const val STOPPED = "stopped"
}

/**
 * D11: a download whose byte count has not moved for longer than this
 * reads as stalled, not "calculating…" — on both the device rows (tracked
 * in [DeviceDownloadsRepository.markProgress]) and the keep rows (tracked
 * in the ViewModel's per-task marks). Thirty seconds: long enough that a
 * slow start or a single slow chunk never trips it.
 */
internal const val DOWNLOAD_STALL_AFTER_MS = 30_000L

/**
 * Lane 3 (7 Dec 2026): how many runner-ups [switchToResumableBackup]
 * may resolve while looking for a resumable copy. Ten: the first
 * resumable 720p runner-up for Toy Story 5 (print 4730) sits at backup
 * index 5, the second (4731) at 6 — both inside the bound — while an
 * unbounded walk of a 39-copy rung would stall a resume for minutes.
 * The walk still stops at the first resumable winner.
 */
internal const val MAX_SWITCH_BACKUP_TRIES = 10

/** One public download as the Downloads screen and the service both see it. */
data class DeviceDownload(
    val id: String,
    val title: String,
    val printLabel: String,
    val state: DeviceDownloadState,
    val bytesDownloaded: Long,
    val bytesTotal: Long,
    val localUri: String?,
    /**
     * The opaque handle this download was enqueued by — the same
     * stream id a detail print or quality rung keeps by. The detail
     * screen matches episode rows against it so a row can say it is
     * already on the device; the id above is a UUID and names nothing
     * outside this store.
     */
    val handle: String = "",
    val mimeType: String,
    val fileName: String,
    /**
     * App-design audit #12: the rolling speed (bytes/second) and the ETA
     * derived from it — 0 / null while calculating, never a guessed number.
     * Live only: a persisted row reloads with no samples, so it reads as
     * calculating until the next progress tick.
     */
    val bytesPerSec: Long = 0L,
    val etaSeconds: Long? = null,
    /**
     * Why this download failed, in viewer words — the stored
     * [DeviceDownloadEntity.error] (the completion gate's specific reason,
     * or the exception that stopped the transfer). Null when the download
     * never failed, or when there is nothing specific to say.
     *
     * Phase 4 (Downloads #5): the stored string is a diagnostic only — it
     * can hold raw backend words ("HTTP 404", byte counts, content types)
     * and must never be painted. What the row paints comes from
     * [errorKind] through [deviceFailureReasonFor] instead; see [toUi].
     */
    val failureReason: String? = null,
    /**
     * The stable failure kind behind [failureReason] — `link_expired`,
     * `host_refused`, `rate_limited`, `transfer_failed`, `incomplete_file`,
     * `save_failed`, or null when the failure was never classified. Old
     * persisted rows carry null and fall back to the generic status line.
     */
    val errorKind: String? = null,
    /**
     * D12: how many times this download has been (re)started — the row
     * names its attempt when it fails. 0 when the count was never recorded
     * (an old persisted row); the row normalizes it to at least 1.
     */
    val attempts: Int = 0,
    /**
     * D11: true while this download is DOWNLOADING and its byte count has
     * not moved for longer than [DOWNLOAD_STALL_AFTER_MS] — the row says
     * "Stalled", not "calculating…". Computed in [toUi] from the
     * last-movement marks; false for every other state.
     */
    val stalled: Boolean = false,
    /**
     * D10: the catalog poster's URL for this file — the server's own poster
     * for the title, carried at enqueue time by the caller that knew it
     * (the Detail screen's post, or Smart Downloads' fetched detail).
     * Null when the enqueue site knew no poster (an old persisted row, or
     * a download started before this field existed): the row paints the
     * initials tile, never a fetched or invented poster.
     */
    val posterUrl: String? = null,
    /**
     * Screenshot pass 2 (30 Nov 2026): why this download is PAUSED — see
     * [DeviceDownloadPauseKind]. Null when it is not paused, or when the
     * pause predates the field (an old persisted row): the row keeps the
     * generic line rather than inventing a cause.
     */
    val pauseKind: String? = null,
    /**
     * Defect C (8 Dec 2026): the quality band this download was enqueued
     * for ("720p", "1080p", ...), carried from the persisted row — see
     * [DeviceDownloadEntity.band]. Null for a row enqueued before the
     * field existed: its band is unknown, so a resume refuses any
     * substitution for it.
     */
    val band: String? = null,
    /**
     * Smart downloader (8 Dec 2026): how many bytes of this row came from
     * the cache prefix the viewer already watched, instead of the network.
     * 0 when nothing was reused. The row paints "Reused X MB from what
     * you watched" from this.
     */
    val reusedBytes: Long = 0L,
) {
    val progress: Float
        get() = if (bytesTotal > 0) {
            (bytesDownloaded.toFloat() / bytesTotal.toFloat()).coerceIn(0f, 1f)
        } else {
            0f
        }

    val percent: Int?
        get() = if (bytesTotal > 0) (progress * 100).toInt().coerceIn(0, 100) else null

    val playing: Boolean get() = state == DeviceDownloadState.READY && !localUri.isNullOrBlank()
    /**
     * D19: a queued row is not downloading yet — offering it Pause is a
     * contradiction. Only a row actually moving can be paused.
     */
    val canPause: Boolean
        get() = state == DeviceDownloadState.DOWNLOADING
    val canResume: Boolean
        get() = state == DeviceDownloadState.PAUSED ||
            state == DeviceDownloadState.FAILED ||
            state == DeviceDownloadState.PARTIAL

    /**
     * Robo run 9: the same shape as the keeps — a print label identical to
     * the title would paint twice on one card, and two files sharing one
     * quality label would speak identically. The row paints the label only
     * when it says something the title does not already say.
     *
     * The title compared against is the one the row PAINTS (the caller
     * passes the display title): frame-audit D3 (29 Nov 2026) replaces a
     * title that is only the print label with "Untitled download", so
     * against the stored title the label would hide and the rank would
     * appear nowhere — against the painted title it is new information
     * and paints once.
     *
     * Audit 3-16 (Dec 2026): the unknown-quality fallback ("Standard
     * quality", displayLabel's answer when a print names no quality at
     * all) also hides — it is the absence of a quality dressed as one,
     * and old rows wear it as a vague "Standard" pill. The stored label
     * stays in the DB; only the paint drops it. A real label ("1080p ·
     * High bitrate", "Rank #1") still paints.
     */
    internal fun shownPrintLabel(displayTitle: String = title): String? =
        printLabel.takeIf { it.isNotBlank() && it != displayTitle && !isUnknownQualityLabel(it) }

    /**
     * The row's spoken print label. The title rides along so two files that
     * share a quality label never speak identically — the painted text stays
     * the short label, the spoken line names the title too (the run-6
     * printSpokenLabel pattern). Same display-title rule as
     * [shownPrintLabel]: the spoken title is the painted one, and a label
     * the row does not paint is not spoken either.
     */
    internal fun printLabelDescription(displayTitle: String = title): String =
        shownPrintLabel(displayTitle)?.let { "$displayTitle — $it" } ?: displayTitle
}

/**
 * Audit 3-16 (Dec 2026): the displayLabel() fallback — a print that names
 * no quality at all is labelled "Standard quality", and old download rows
 * stored that fallback as their print label. It is not a quality claim,
 * so the row paints (and speaks) nothing for it. Shared by the device
 * rows and the keep rows, which carry the same stored fallback.
 */
internal const val UNKNOWN_QUALITY_LABEL: String = "Standard quality"

internal fun isUnknownQualityLabel(label: String): Boolean =
    label.trim().equals(UNKNOWN_QUALITY_LABEL, ignoreCase = true)

/** What one enqueue attempt did, so the caller can say something true to the viewer. */
sealed interface DeviceDownloadResult {
    data class Enqueued(val download: DeviceDownload) : DeviceDownloadResult
    data object NeedsPermission : DeviceDownloadResult
    data class Refused(val message: String) : DeviceDownloadResult
}

/**
 * DL-7 (7 Dec 2026): what one Resume/Retry tap did, so the caller can say
 * something true to the viewer. A tap that starts nothing must not stay
 * silent — the old Unit return left an exhausted retry and a failed
 * re-resolve with no visible answer at all, and the row sat unchanged.
 * (Offline is answered before the call, by the caller's own connectivity
 * check — the probe has no active network under Robolectric, so the repo
 * must never gate on it.)
 */
sealed interface DeviceResumeOutcome {
    /** The row re-queued and the service started (or will start) it. */
    data object Started : DeviceResumeOutcome
    /** The row is gone, or in a state Resume cannot move — nothing started. */
    data object NotResumable : DeviceResumeOutcome
    /** The row already used all six tries — there is no seventh. */
    data object Exhausted : DeviceResumeOutcome
    /** The fresh resolve failed — the row stays exactly as it was. */
    data object ResolveFailed : DeviceResumeOutcome
}

/**
 * DL-1 (7 Dec 2026): the device-file fit check — the mirror of Detail's
 * freeSpaceVerdictFor for the repository, so every enqueue site gets the
 * check, not only the Detail screen that already checks the prepare size
 * (Smart Downloads never asked). The rule is the same: the file plus a
 * 500 MB floor must fit in the external volume's free space; when the
 * server named no size, only the floor is checked. A storage read that
 * fails assumes room — the download's own failure is the honest answer
 * then, not a false "not enough space". Pure, so a unit test pins it.
 */
internal sealed interface DeviceFileSpaceVerdict {
    data object Ok : DeviceFileSpaceVerdict
    data class NotEnough(val neededBytes: Long, val freeBytes: Long) : DeviceFileSpaceVerdict
}

/** The floor Detail's check uses (DOWNLOAD_SPACE_FLOOR_BYTES) — one rule, two doors. */
internal const val DEVICE_DOWNLOAD_SPACE_FLOOR_BYTES: Long = 500L * 1024L * 1024L

internal fun deviceFileFreeSpaceVerdict(freeBytes: Long, sizeBytes: Long?): DeviceFileSpaceVerdict {
    val size = sizeBytes?.takeIf { it > 0 }
    val required = (size ?: 0L) + DEVICE_DOWNLOAD_SPACE_FLOOR_BYTES
    if (freeBytes >= required) return DeviceFileSpaceVerdict.Ok
    return DeviceFileSpaceVerdict.NotEnough(size ?: DEVICE_DOWNLOAD_SPACE_FLOOR_BYTES, freeBytes)
}

/**
 * The persisted half of one public download. [url] is always our own redirector — the server's
 * resolve answer is used only to verify the handle and name the container, never to learn an
 * upstream location. The service owns the bytes; this class owns the durable state and the
 * observable list both screens read.
 */
data class DeviceDownloadEntity(
    val id: String = "",
    val handle: String = "",
    val url: String = "",
    val title: String = "",
    val printLabel: String = "",
    val mimeType: String = "video/mp4",
    val fileName: String = "",
    val bytesDownloaded: Long = 0L,
    val bytesTotal: Long = 0L,
    val state: DeviceDownloadState = DeviceDownloadState.QUEUED,
    val localUri: String? = null,
    val enqueuedAt: Long = 0L,
    val error: String? = null,
    /**
     * Phase 4 (Downloads #5): the stable failure kind behind [error] —
     * see [DeviceDownload.errorKind]. Gson tolerates the missing field on
     * old persisted rows (null). The stored [error] string stays as the
     * diagnostic; it stops being displayed.
     */
    val errorKind: String? = null,
    /**
     * D12: how many times this download has been (re)started — 1 on the
     * first enqueue, +1 on every resume. Old persisted rows carry no
     * field and read 0 (never recorded), never 1. The row names its
     * attempt when it fails, so a retry is a counted try.
     */
    val attempts: Int = 0,
    /**
     * D10: the catalog poster's URL, carried at enqueue time by the
     * caller that knew it — the Detail screen's post, or Smart
     * Downloads' fetched detail. Gson tolerates the missing field on
     * old persisted rows (null): those rows keep the initials tile.
     * Never fetched here and never invented: null means "no poster
     * known", and the row paints the tile.
     */
    val posterUrl: String? = null,
    /**
     * Screenshot pass 2 (30 Nov 2026): why this row is PAUSED — see
     * [DeviceDownloadPauseKind]. Gson tolerates the missing field on old
     * persisted rows (null): those rows keep the generic pause line.
     */
    val pauseKind: String? = null,
    /**
     * Smart downloader (8 Dec 2026): how many bytes of this row came from
     * the cache prefix the viewer already watched, instead of the network.
     * 0 for every old row and every download that started from zero. Gson
     * tolerates the missing field on old persisted rows (0). Cleared by
     * [resetResume]: a restart from zero discards the reused bytes.
     */
    val reusedBytes: Long = 0L,
    /**
     * The rung's other copies for this quality (3 Dec 2026, Doraemon):
     * the same-band runner-ups the quality sheet promises ("N more
     * copies if this one fails"). A retry after a transport stall fails
     * over to the next handle here instead of re-trying the same stalled
     * copy six times. Gson tolerates the missing field on old persisted
     * rows (empty): those rows have nowhere to fail over to and keep the
     * old re-resolve-the-same-handle behaviour.
     */
    val backupHandles: List<String> = emptyList(),
    /**
     * Defect C (8 Dec 2026): the quality band this row was enqueued for
     * ("720p", "1080p", ...). The enqueue-time check
     * [StreamResponse.substitutionAcceptableFor] needs it, and the row
     * is the only place that survives a restart — before this field the
     * band was a parameter of [DeviceDownloadsRepository.enqueue] that
     * died at the call site, so a resume after a restart could not tell
     * a same-quality substitution from a quality change and refused
     * both. Gson tolerates the missing field on old persisted rows
     * (null): those rows keep the strict rule — any substitution is
     * refused — because the band they were enqueued for is unknown.
     */
    val band: String? = null,
    /**
     * HLS-to-file (9 Dec 2026): true when this row is a segmented playlist being saved
     * as a real file by [HlsFileDownloader], not a single file. The service drives it
     * down a different transfer path, and a resume re-resolves the playlist instead of
     * Range-continuing a file. Gson tolerates the missing field on old persisted rows
     * (false): every row enqueued before this field existed is a single file.
     */
    val hlsFile: Boolean = false,
    /**
     * HLS-to-file (9 Dec 2026): the per-stream headers for this download's playlist,
     * segment and key fetches — fed from `PlaybackInfo.httpHeaders` at enqueue time
     * (the fix #1 seam: the same source #1 wires into playback). Empty when the tap
     * never played the rung, or until #1 lands — then the fetches send User-Agent
     * only, exactly like the single-connection path today. Gson tolerates the missing
     * field on old persisted rows (empty). Never logged, never shown.
     */
    val httpHeaders: Map<String, String> = emptyMap(),
)

/**
 * Public, user-visible downloads written to `Movies/RaddStream/` by [DownloadService].
 * Kept separate from the in-app cache engine: these bytes survive the app and play in
 * any video player.
 *
 * The repository is also the service's durable memory. Progress is held in memory and
 * flushed at a human pace (about once a second) so a long download does not rewrite
 * SharedPreferences for every network chunk, while a pause, failure or completion is
 * always persisted before the UI hears about it.
 */
@Singleton
class DeviceDownloadsRepository @Inject constructor(
    @ApplicationContext val context: Context,
    private val apiProvider: ApiProvider,
    private val syncAccountRepository: SyncAccountRepository,
) {
    private val gson: Gson = buildRaddGson()
    private val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    private val _downloads = MutableStateFlow<List<DeviceDownload>>(emptyList())
    val downloads: StateFlow<List<DeviceDownload>> = _downloads.asStateFlow()

    private var persistedAt = HashMap<String, Long>()

    // 1-23 ROOT CAUSE (Dec 2026): these three maps MUST stay above the init
    // block. Kotlin runs property initializers and init blocks in textual
    // order, and init emits the loaded ledger through toUi(), which reads
    // liveRates/lastBytesChange. Declared below init (as they were), the
    // maps are still null when init runs — so a NON-EMPTY ledger NPEs in
    // toUi() during Hilt injection, before any frame: the cold-start crash
    // after a download-only cycle. An empty ledger never calls toUi()
    // (emit over []), which is why browse-only never crashed and no
    // existing test caught it — every existing test seeds an empty ledger.
    // Never move live-rate state below init again.

    /** Rolling progress samples per download (bytes, monotonic ms), last five only. */
    private val speedSamples = HashMap<String, ArrayDeque<Pair<Long, Long>>>()

    /** Live (speed, ETA) per download, derived from [speedSamples]. */
    private val liveRates = HashMap<String, Pair<Long, Long?>>()

    /** D11: last (bytes, wall-clock ms) at which each download's byte count actually moved. */
    private val lastBytesChange = HashMap<String, Pair<Long, Long>>()

    init {
        // 1-23 hardening: this runs during Hilt injection, before any frame —
        // a corrupt ledger must never crash cold start. A failure here starts
        // with an empty ledger (the poisoned JSON is overwritten by the next
        // persist) and leaves a breadcrumb, so the next crash report says so.
        // The breadcrumb sits outside the guard on purpose: observability
        // must never be the thing that trips the fallback.
        var loadedCount: Int? = null
        runCatching {
            // A row left mid-flight by a dead process is restored to QUEUED so it
            // can auto-continue without requiring a manual Resume tap.
            val (entries, _) = recoverInterruptedEntries(load())
            persist(entries)
            emit(entries)
            loadedCount = entries.size
        }.onFailure {
            CrashRecorder.recordCaught("downloads-init", it)
            memory = emptyList()
            _downloads.value = emptyList()
        }
        loadedCount?.let { CrashRecorder.breadcrumb("downloads: ledger loaded, $it rows") }
    }

    /**
     * Resumes any downloads that are queued or were interrupted mid-flight.
     * Transitions interrupted tasks back to QUEUED and triggers DownloadService.
     */
    fun autoResumeInterrupted() {
        val (entries, changed) = recoverInterruptedEntries(load())
        if (changed) {
            persist(entries)
            emit(entries)
        }
        val next = entries.firstOrNull { it.state == DeviceDownloadState.QUEUED }
        if (next != null) {
            runCatching { DownloadService.start(context, next.id) }
        }
    }

    /** API 28 and older need the legacy write permission; API 29+ writes through MediaStore. */
    fun hasWriteAccess(): Boolean =
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q ||
            ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.WRITE_EXTERNAL_STORAGE,
            ) == PackageManager.PERMISSION_GRANTED

    /**
     * DL-1: free bytes on the volume a device file lands on (the public
     * Movies dir lives on external storage; the app-specific dir is the
     * same volume, which is the same read Detail's check makes). A failed
     * read assumes room — Long.MAX_VALUE passes the fit check, so a
     * storage read that fails never refuses a download the disk could
     * have held.
     */
    private fun externalFreeBytes(): Long = runCatching {
        val dir = context.getExternalFilesDir(null) ?: return Long.MAX_VALUE
        StatFs(dir.path).availableBytes
    }.getOrDefault(Long.MAX_VALUE)

    /**
     * D10: [posterUrl] is the catalog poster's URL when the caller already
     * knows it — the Detail screen's post, or Smart Downloads' fetched
     * detail. It is stored on the row as-is, never fetched or validated
     * here: a blank or unknown poster stays null and the row paints the
     * initials tile. Old callers pass nothing and old rows carry nothing.
     */
    suspend fun enqueue(
        handle: String,
        title: String,
        printLabel: String,
        posterUrl: String? = null,
        backupHandles: List<String> = emptyList(),
        // Verified-only downloads (Dec 2026): the prepare answer's own
        // filename for this copy — used verbatim (see [verbatimFileName]),
        // never rebuilt from the title + label. Null for every enqueue
        // that did not come from a prepare answer, which keeps the old
        // derived name.
        fileName: String? = null,
        // 7 Dec 2026 (flaky failed-load retry, Defect C): the picked
        // band ("720p") — a same-quality failover substitution is
        // acceptable against it. Null when the caller never named one:
        // the strict 1-2 rule stands. Defect C remainder (8 Dec 2026):
        // the band is now STORED on the row ([DeviceDownloadEntity.band]),
        // so a resume after a restart can judge a substitution too —
        // and season keeps and Smart Downloads name it (their plan's
        // best print's resolution), so their rows fail over the same way.
        band: String? = null,
        // Reuse-proven-play-link (Dec 2026): a descriptor the caller
        // already fetched for this handle — the detail keep's resolve,
        // or the player's own descriptor for the handle it is streaming
        // now. When given, the metadata ask below is skipped: one tap
        // costs one ask instead of two. Null for every caller that
        // never asked, which keeps the old ask. The pairing is the
        // caller's contract: the descriptor must name this handle (the
        // server mints fresh handles per resolve, so the descriptor
        // carries no field that names the asked handle, and a
        // mismatched descriptor would download the wrong file). The
        // substitution check below is the backstop for server-named
        // substitutions only.
        resolvedMeta: StreamResponse? = null,
    ): DeviceDownloadResult = withContext(Dispatchers.IO) {
        if (handle.isBlank()) return@withContext DeviceDownloadResult.Refused(
            "This copy has no address to download.",
        )
        if (!hasWriteAccess()) return@withContext DeviceDownloadResult.NeedsPermission

        val entries = load()
        entries.firstOrNull { it.handle == handle && it.state != DeviceDownloadState.FAILED }
            ?.let { existing ->
                when (existing.state) {
                    DeviceDownloadState.QUEUED ->
                        runCatching { DownloadService.start(context, existing.id) }
                    DeviceDownloadState.PAUSED, DeviceDownloadState.PARTIAL -> requestResume(existing.id)
                    else -> Unit
                }
                return@withContext DeviceDownloadResult.Enqueued(existing.toUi())
            }

        val baseUrl = runCatching { apiProvider.currentBaseUrl() }.getOrNull()
            ?: return@withContext DeviceDownloadResult.Refused(
                "Connect to a catalog server before downloading.",
            )
        // Reuse-proven-play-link (Dec 2026): a descriptor the caller
        // already fetched for this handle stands in for the ask below —
        // one tap, one ask. A caller that never asked passes null and
        // the ask runs as before.
        val meta = resolvedMeta
            ?: runCatching { apiProvider.current().resolveStream(handle, "0") }.getOrNull()
        if (meta == null || !meta.success || meta.streamId == null) {
            return@withContext DeviceDownloadResult.Refused(
                "The server could not verify this copy just now. Try another version.",
            )
        }
        // 3 Dec 2026 (inventory 1-2): the descriptor may name a failover
        // substitution — `resolved_stream_id` is the winner's handle, a
        // different file than the one the viewer picked (the 3 Dec re-test:
        // a 720p press banked a 25.59 GB 1080p BluRay). Never fetch a
        // different file than the user picked: refuse before any byte moves.
        // Absent when the pressed copy served, so a plain descriptor passes.
        // 7 Dec 2026 (flaky failed-load retry, Defect C): the one
        // exception — a substitution to the SAME quality as the picked
        // band is the picked file under a fresh handle (the server mints
        // resolved handles per resolve), so it stands; anything else is
        // still refused. The download URL is built from the asked handle
        // either way — the server substitutes again at serve time.
        if (!meta.substitutionAcceptableFor(handle, band)) {
            return@withContext DeviceDownloadResult.Refused(
                "This copy is no longer available; the server offered a different file instead. Try another version.",
            )
        }
        val mime = videoMime(meta.mimeType, meta.kind)
            ?: return@withContext DeviceDownloadResult.Refused(
                "This copy is a web page or a segmented playlist, not one downloadable video file.",
            )
        // DL-1 (7 Dec 2026): the up-front fit check, on the resolve's own
        // size — Detail checks the prepare size first, but this is the
        // backstop for every caller that never asked (Smart Downloads) and
        // for a resolve whose size differs from the prepare's. A refusal
        // names the real numbers, in the same words Detail uses.
        when (val room = deviceFileFreeSpaceVerdict(externalFreeBytes(), meta.fileSizeBytes)) {
            is DeviceFileSpaceVerdict.NotEnough -> return@withContext DeviceDownloadResult.Refused(
                "Not enough space. This needs ${DownloadService.formatBytes(room.neededBytes)}, " +
                    "you have ${DownloadService.formatBytes(room.freeBytes)} free.",
            )
            is DeviceFileSpaceVerdict.Ok -> Unit
        }

        val cleanTitle = title.trim().ifBlank { "Video" }.let {
            // Frame-audit D3 (29 Nov 2026): never store the quality label
            // as the title — a row titled "Standard quality" is the D3/D5
            // bug. The display guard still covers older rows; this stops
            // new ones at the door.
            if (it.equals(printLabel.trim(), ignoreCase = true)) "Video" else it
        }
        val cleanLabel = printLabel.trim()
        // Client-side decrypt: this copy's bytes are ciphertext, and the
        // download endpoint answers the descriptor for it, not a 302. Start
        // the decrypting proxy and download clear bytes from its loopback
        // URL. A start failure is a plain refusal — never a download of
        // ciphertext. One proxy serves the whole process: starting a
        // DIFFERENT decrypting copy later stops this one, so a mega download
        // interrupted that way fails and can be resumed, not silently saved
        // as garbage.
        val downloadUrl = if (meta.decrypt?.lowercase() == "aes-ctr") {
            MegaProxyHolder.start(meta) ?: return@withContext DeviceDownloadResult.Refused(
                when (MegaProxyHolder.lastError) {
                    MegaStartError.Quota -> "MEGA's free limit is used up for now — this copy needs a few hours. Try another version."
                    MegaStartError.Dead -> "This copy is gone from MEGA. Try another version."
                    MegaStartError.Network -> "MEGA did not answer right now. Check your connection and try again."
                    else -> "This copy could not be opened. Try another version."
                },
            )
        } else {
            withVipPass(
                // 2026-11-12 rework: in-app downloads fetch through our own
                // `/api/v1/download` endpoint, not the play redirector and
                // never a browser — the server 302s to the file and the
                // download service follows it with Range resume.
                downloadRedirectUrl(baseUrl, handle),
                // Session 123: the same VIP pass rides the download URL, so
                // a VIP download of a premium print saves instead of 402ing.
                syncAccountRepository.currentVipPass(),
            )
        }
        // G1 (9 Dec 2026): the resolve answer's own per-URL headers ride
        // this download — registered against the exact URL the service
        // will fetch, so the single-connection and segmented paths send
        // them. In-memory only: a restart forgets them and the download
        // fetches exactly as before. A loopback decrypt-proxy URL
        // registers nothing (see UrlHeaderRegistry.register).
        UrlHeaderRegistry.shared.register(downloadUrl, meta.headers)
        val entry = DeviceDownloadEntity(
            id = UUID.randomUUID().toString(),
            handle = handle,
            url = downloadUrl,
            title = cleanTitle,
            printLabel = cleanLabel,
            mimeType = mime,
            fileName = fileName?.trim()?.takeIf { it.isNotEmpty() }
                ?.let { verbatimFileName(it, entries) }
                ?: uniqueFileName(cleanTitle, cleanLabel, extensionFor(mime), entries),
            bytesTotal = meta.fileSizeBytes ?: 0L,
            state = DeviceDownloadState.QUEUED,
            enqueuedAt = System.currentTimeMillis(),
            // D12: the first start is attempt 1 — every resume after it counts up from here.
            attempts = 1,
            // D10: the caller's poster, stored as-is — blank means unknown, never a tile URL.
            posterUrl = posterUrl?.takeIf { it.isNotBlank() },
            // 3 Dec 2026: the rung's other copies ride along, so a retry
            // after a transport stall can fail over to the next one.
            backupHandles = backupHandles.filter { it.isNotBlank() && it != handle },
            // Defect C (8 Dec 2026): the band rides along too — it is the
            // only thing that survives a restart and lets a resume tell a
            // same-quality substitution from a quality change.
            band = band?.trim()?.takeIf { it.isNotBlank() },
        )
        val updated = entries + entry
        persist(updated)
        emit(updated)
        val started = runCatching { DownloadService.start(context, entry.id) }.isSuccess
        if (!started) {
            update(entry.id) {
                it.copy(state = DeviceDownloadState.FAILED, error = "The system refused to start the download.")
            }
            return@withContext DeviceDownloadResult.Refused(
                "The system would not start the download. Try again from the app.",
            )
        }
        DeviceDownloadResult.Enqueued(entry.toUi())
    }

    /**
     * HLS-to-file (9 Dec 2026): enqueue a segmented playlist as a real public file, on
     * the viewer's own "Save as file" choice — the ONLY way an HLS title becomes a device
     * file. The mime gate in [enqueue] still refuses playlists as files; this is the
     * explicit path around it, and it verifies the same things first: the handle
     * resolves, the substitution (if any) is acceptable for the picked band, and the
     * descriptor really is a playlist (not a file wearing an mpegurl mime — the 1-20
     * rule, read through [KeepIdentity.linkKindFor], the same rule the detail screen
     * routes on).
     *
     * The row starts with an unknown total (a playlist names no size — the service learns
     * it segment by segment) and a provisional `.mp4` name (the real container is only
     * known once the playlist is read: `.mp4` with an `#EXT-X-MAP` init segment, else
     * `.ts` — the service renames it at completion). The row carries no backup handles:
     * an HLS-file retry re-resolves the SAME handle, because a different copy is a
     * different playlist and the signature resume is only valid for this one.
     *
     * [headers] are the per-stream headers for the playlist, segment and key fetches —
     * fed from `PlaybackInfo.httpHeaders` by the caller (the fix #1 seam). A ciphertext
     * copy (`aes-ctr`) is refused: its bytes need the decrypting proxy, and a playlist
     * of ciphertext is not an HLS file.
     */
    suspend fun enqueueHlsFile(
        handle: String,
        title: String,
        printLabel: String,
        posterUrl: String? = null,
        fileName: String? = null,
        band: String? = null,
        headers: Map<String, String> = emptyMap(),
        resolvedMeta: StreamResponse? = null,
    ): DeviceDownloadResult = withContext(Dispatchers.IO) {
        if (handle.isBlank()) return@withContext DeviceDownloadResult.Refused(
            "This copy has no address to download.",
        )
        if (!hasWriteAccess()) return@withContext DeviceDownloadResult.NeedsPermission

        val entries = load()
        entries.firstOrNull { it.handle == handle && it.state != DeviceDownloadState.FAILED }
            ?.let { existing ->
                when (existing.state) {
                    DeviceDownloadState.QUEUED ->
                        runCatching { DownloadService.start(context, existing.id) }
                    DeviceDownloadState.PAUSED, DeviceDownloadState.PARTIAL -> requestResume(existing.id)
                    else -> Unit
                }
                return@withContext DeviceDownloadResult.Enqueued(existing.toUi())
            }

        val baseUrl = runCatching { apiProvider.currentBaseUrl() }.getOrNull()
            ?: return@withContext DeviceDownloadResult.Refused(
                "Connect to a catalog server before downloading.",
            )
        val meta = resolvedMeta
            ?: runCatching { apiProvider.current().resolveStream(handle, "0") }.getOrNull()
        if (meta == null || !meta.success || meta.streamId == null) {
            return@withContext DeviceDownloadResult.Refused(
                "The server could not verify this copy just now. Try another version.",
            )
        }
        if (!meta.substitutionAcceptableFor(handle, band)) {
            return@withContext DeviceDownloadResult.Refused(
                "This copy is no longer available; the server offered a different file instead. Try another version.",
            )
        }
        if (meta.decrypt?.lowercase() == "aes-ctr") {
            return@withContext DeviceDownloadResult.Refused(
                "This copy cannot be saved as a file. Try another version.",
            )
        }
        // The 1-20 rule, through the same mapping the detail screen routes on: only a
        // genuine playlist takes the HLS-file path. A file wearing an mpegurl mime is
        // a device file, not a playlist — it belongs to enqueue, not here.
        if (KeepIdentity.linkKindFor(meta.mimeType, null, meta.kind, meta.fileSizeBytes) != CacheCoordinator.KIND_HLS) {
            return@withContext DeviceDownloadResult.Refused(
                "This copy is not a segmented stream, so it cannot be saved this way.",
            )
        }
        // DL-1: the up-front fit check, on the floor only — a playlist names no size,
        // so only the 500 MB floor is checked, never a guessed total.
        when (val room = deviceFileFreeSpaceVerdict(externalFreeBytes(), null)) {
            is DeviceFileSpaceVerdict.NotEnough -> return@withContext DeviceDownloadResult.Refused(
                "Not enough space. This needs ${DownloadService.formatBytes(room.neededBytes)}, " +
                    "you have ${DownloadService.formatBytes(room.freeBytes)} free.",
            )
            is DeviceFileSpaceVerdict.Ok -> Unit
        }

        val cleanTitle = title.trim().ifBlank { "Video" }.let {
            if (it.equals(printLabel.trim(), ignoreCase = true)) "Video" else it
        }
        val cleanLabel = printLabel.trim()
        val downloadUrl = withVipPass(
            downloadRedirectUrl(baseUrl, handle),
            syncAccountRepository.currentVipPass(),
        )
        val entry = DeviceDownloadEntity(
            id = UUID.randomUUID().toString(),
            handle = handle,
            url = downloadUrl,
            title = cleanTitle,
            printLabel = cleanLabel,
            // Provisional: the real container is only known once the playlist is read.
            mimeType = "video/mp4",
            fileName = fileName?.trim()?.takeIf { it.isNotEmpty() }
                ?.let { verbatimFileName(it, entries) }
                ?: uniqueFileName(cleanTitle, cleanLabel, "mp4", entries),
            // Unknown until the playlist is parsed: the service learns it segment by
            // segment and reports an estimate, never a guessed total.
            bytesTotal = 0L,
            state = DeviceDownloadState.QUEUED,
            enqueuedAt = System.currentTimeMillis(),
            attempts = 1,
            posterUrl = posterUrl?.takeIf { it.isNotBlank() },
            // No backup failover: a different copy is a different playlist, and the
            // signature resume is only valid for this handle's playlist.
            backupHandles = emptyList(),
            band = band?.trim()?.takeIf { it.isNotBlank() },
            hlsFile = true,
            httpHeaders = headers,
        )
        val updated = entries + entry
        persist(updated)
        emit(updated)
        val started = runCatching { DownloadService.start(context, entry.id) }.isSuccess
        if (!started) {
            update(entry.id) {
                it.copy(state = DeviceDownloadState.FAILED, error = "The system refused to start the download.")
            }
            return@withContext DeviceDownloadResult.Refused(
                "The system would not start the download. Try again from the app.",
            )
        }
        DeviceDownloadResult.Enqueued(entry.toUi())
    }

    fun requestPause(id: String) {
        val current = load().firstOrNull { it.id == id } ?: return
        if (current.state != DeviceDownloadState.QUEUED &&
            current.state != DeviceDownloadState.DOWNLOADING
        ) {
            return
        }
        // Screenshot pass 2 (30 Nov 2026): this is the in-app Pause tap
        // (button or swipe) — the cause is the user, not a death.
        update(id) { it.copy(state = DeviceDownloadState.PAUSED, pauseKind = DeviceDownloadPauseKind.USER) }
        DownloadService.pause(context, id)
    }

    /**
     * Phase 4 (Downloads #5 + APP-05 §3.1): a 404/410 retry must re-resolve
     * the handle first — re-GETting the same redirector URL can only 404
     * again unless the server's bank is refreshed. One user tap = at most
     * one `resolveStream` call; no automatic retry loop, no retry on
     * 429/403. 9 Dec 2026 (re-mint, G2): a re-resolved retry of the SAME
     * handle resumes from the stored byte offset when the fresh descriptor
     * names the same file (same byte count) — it restarts from zero only
     * when the fresh resolve names a different file, because resuming at
     * the old offset into a different file corrupts it.
     *
     * 3 Dec 2026 (Doraemon): a transport stall (`transfer_failed`) is
     * the COPY's failure, not the link's — re-trying the same URL burns
     * all six attempts on a stalled copy. The retry fails over to the
     * next stored copy for this quality instead, and re-resolves the
     * handle on every stall retry (not only on `link_expired`), so a
     * retry can pick a fresh copy. The six-attempt cap bounds the TOTAL
     * attempts across copies: a FAILED/PARTIAL row already at the cap
     * stays failed — there is no seventh try. A USER-PAUSED row may
     * always resume (a pause is not a failed attempt); its count is
     * still clamped, never stored past the cap.
     *
     * DL-7 (7 Dec 2026): the answer is an outcome, not silence — the
     * caller (Downloads screen) says what happened when nothing starts:
     * exhausted, or a resolve that failed. The old Unit return left both
     * with no visible answer and the row sitting unchanged. (Offline is
     * answered by the caller's own check before it calls here.)
     */
    suspend fun requestResume(id: String): DeviceResumeOutcome {
        val current = load().firstOrNull { it.id == id } ?: return DeviceResumeOutcome.NotResumable
        if (current.state != DeviceDownloadState.PAUSED &&
            current.state != DeviceDownloadState.FAILED &&
            current.state != DeviceDownloadState.PARTIAL
        ) {
            return DeviceResumeOutcome.NotResumable
        }
        if ((current.state == DeviceDownloadState.FAILED ||
                current.state == DeviceDownloadState.PARTIAL) &&
            RetryPolicy.isExhausted(current.attempts)
        ) {
            return DeviceResumeOutcome.Exhausted
        }
        if (current.errorKind == DeviceDownloadErrorKind.LINK_EXPIRED) {
            // 9 Dec 2026 (re-mint, G2): the same handle, re-resolved — when
            // the fresh descriptor names the same file, the stored bytes
            // are kept and the download Range-resumes from them instead of
            // restarting from zero. A different file still restarts.
            val started = reResolveAndRequeue(
                id, current.handle, current.backupHandles, current.band,
                keepOffsetWhenSameFile = true,
            )
            return if (started) {
                DeviceResumeOutcome.Started
            } else {
                DeviceResumeOutcome.ResolveFailed
            }
        }
        if (current.errorKind == DeviceDownloadErrorKind.TRANSFER_FAILED) {
            val nextHandle = current.backupHandles.firstOrNull()
            val started = if (nextHandle != null) {
                reResolveAndRequeue(id, nextHandle, current.backupHandles.drop(1), current.band)
            } else {
                reResolveAndRequeue(id, current.handle, current.backupHandles, current.band)
            }
            return if (started) DeviceResumeOutcome.Started else DeviceResumeOutcome.ResolveFailed
        }
        // D12: a plain resume counts as an attempt too.
        update(id) { it.copy(state = DeviceDownloadState.QUEUED, error = null, errorKind = null, attempts = RetryPolicy.nextAttempt(it.attempts)) }
        runCatching { DownloadService.start(context, id) }
        return DeviceResumeOutcome.Started
    }

    /**
     * Build the download URL a fresh resolve names for [handle]: the
     * redirector address for the handle, or the decrypting-proxy URL for a
     * Mega AES-CTR copy (detected via the fresh resolve metadata, never by
     * sniffing the URL string). Null when no URL can be built — the base
     * URL is unknown, or the proxy could not start — so the caller leaves
     * the row exactly as it was.
     */
    private suspend fun freshDownloadUrl(handle: String, meta: StreamResponse): String? {
        if (meta.decrypt?.lowercase() == "aes-ctr") {
            // Mega AES-CTR entries take the proxy branch: their URL is a
            // loopback proxy URL, not the redirector.
            return MegaProxyHolder.start(meta)
        }
        val baseUrl = runCatching { apiProvider.currentBaseUrl() }.getOrNull() ?: return null
        return withVipPass(
            downloadRedirectUrl(baseUrl, handle),
            syncAccountRepository.currentVipPass(),
        )
    }

    /**
     * 9 Dec 2026 (re-mint, G2): does the fresh descriptor name the SAME
     * file the row already holds bytes of? The proof is the byte count:
     * the fresh `fileSizeBytes` equals the row's stored `bytesTotal`
     * (both known), on the same handle the row was enqueued for, with a
     * substitution the band check already accepted. A different size is a
     * different file — resuming at the old offset into it would corrupt
     * it — so only an exact match keeps the offset. Size is the only
     * identity the client has (the server serves no hash); same handle +
     * same band + same size is the strongest same-file proof available.
     */
    private fun isSameFileAsRow(meta: StreamResponse, row: DeviceDownloadEntity): Boolean {
        val freshSize = meta.fileSizeBytes?.takeIf { it > 0 } ?: return false
        return row.bytesTotal > 0 && freshSize == row.bytesTotal
    }

    /**
     * Re-mint the row's own handle in place, for a download whose signed
     * URL expired mid-transfer: re-resolve the SAME handle and re-point
     * the row at the fresh URL — without touching the stored byte offset,
     * the state, or the attempt count — so the service's next Range
     * request continues from the bytes already on disk. The caller is the
     * service itself, already driving this id, so this never starts the
     * service and never re-queues: it only swaps the URL under a running
     * download. False when there is nothing worth saving (no bytes yet),
     * when the resolve fails, when the fresh descriptor substitutes a
     * different quality, or when it names a different file (different
     * size) — the caller then keeps the existing failure, which restarts
     * from zero on the next manual resume as before.
     */
    internal suspend fun reMintSameHandle(id: String): Boolean = withContext(Dispatchers.IO) {
        val current = load().firstOrNull { it.id == id } ?: return@withContext false
        if (current.bytesDownloaded <= 0L) return@withContext false
        val meta = runCatching { apiProvider.current().resolveStream(current.handle, "0") }.getOrNull()
        if (meta == null || !meta.success || meta.streamId == null) return@withContext false
        if (!meta.substitutionAcceptableFor(current.handle, current.band)) return@withContext false
        if (!isSameFileAsRow(meta, current)) return@withContext false
        val downloadUrl = freshDownloadUrl(current.handle, meta) ?: return@withContext false
        update(id) {
            it.copy(
                url = downloadUrl,
                error = null,
                errorKind = null,
            )
        }
        true
    }

    /**
     * Re-resolve one handle and re-queue the row against the fresh URL,
     * restarting from zero. Shared by the expired-link retry (the same
     * handle) and the transport-stall failover (the next stored copy).
     * A failed resolve leaves the row FAILED exactly as it was — the row
     * already says so in viewer words. Do not start the service, do not
     * loop. Returns true only when the row re-queued against a fresh URL.
     *
     * Defect C (8 Dec 2026): the refusal below is the band check, not the
     * old strict one — a re-resolve that substitutes a DIFFERENT file is
     * refused, but one that substitutes a same-quality copy of the SAME
     * file (the server's own [StreamResponse.resolvedQuality] equals the
     * row's [DeviceDownloadEntity.band]) is the resume-switch the viewer
     * asked for: the link the row was enqueued for is dead, the same
     * quality still plays. [band] is the row's stored band; null (an old
     * row) keeps the strict rule, because the band it was enqueued for
     * is unknown.
     *
     * 9 Dec 2026 (re-mint, G2): [keepOffsetWhenSameFile] is true only on
     * the expired-link retry, for the SAME handle: when the fresh
     * descriptor names the same file (see [isSameFileAsRow]) the stored
     * byte offset is kept and the re-queued download Range-resumes from
     * it instead of restarting from zero. A different file, a backup
     * handle, or a transport stall still restarts from zero exactly as
     * before — the fresh resolve may name a different file there, and a
     * resume at the old offset into it would corrupt it.
     */
    private suspend fun reResolveAndRequeue(
        id: String,
        handle: String,
        remainingBackups: List<String>,
        band: String? = null,
        keepOffsetWhenSameFile: Boolean = false,
    ): Boolean {
        val current = load().firstOrNull { it.id == id }
        val meta = runCatching { apiProvider.current().resolveStream(handle, "0") }.getOrNull()
        if (meta == null || !meta.success || meta.streamId == null) {
            return false
        }
        // Defect C (8 Dec 2026): the same refusal as enqueue (inventory
        // 1-2), judged by the row's band — a same-quality substitution
        // re-queues, a different-quality one leaves the row FAILED
        // exactly as it was. The download URL is built from the asked
        // handle either way: the server substitutes again at serve time.
        if (!meta.substitutionAcceptableFor(handle, band)) {
            return false
        }
        val downloadUrl = freshDownloadUrl(handle, meta) ?: return false
        // Restart from zero, unless this is the same-handle expiry retry
        // and the fresh resolve names the same file: then the offset is
        // kept and the download resumes from it. resetResume also clears
        // the segment journal, whose ranges describe bytes of a download
        // that no longer exists — skipped only when the file is provably
        // the same, so the journal's ranges still describe it.
        val keepOffset = keepOffsetWhenSameFile && current != null &&
            handle == current.handle && isSameFileAsRow(meta, current)
        if (!keepOffset) {
            resetResume(id)
        }
        update(id) {
            it.copy(
                url = downloadUrl,
                handle = handle,
                backupHandles = remainingBackups,
                state = DeviceDownloadState.QUEUED,
                // HLS-to-file (9 Dec 2026): the resolve's file_size_bytes is the PLAYLIST's
                // size (~1 KB), not the title's — applying it here would paint "1 KB" on
                // a gigabyte download and clamp progress to 100%. An HLS-file row keeps
                // an unknown total until the service re-parses the playlist.
                bytesTotal = if (it.hlsFile) 0L else meta.fileSizeBytes?.takeIf { size -> size > 0 } ?: it.bytesTotal,
                error = null,
                errorKind = null,
                // D12: a re-resolved retry is a fresh start — and a counted one.
                attempts = RetryPolicy.nextAttempt(it.attempts),
            )
        }
        runCatching { DownloadService.start(context, id) }
        return true
    }

    /**
     * Lane 3 (7 Dec 2026): the resume-time trigger for the switch below.
     * A resume with bytes and no journal never runs a segmented attempt,
     * so the fallback that used to call [switchToResumableBackup] never
     * fires — the row restarts from zero on a copy that ignores Range.
     * Resolve the CURRENT copy once: a copy that resolves resumable
     * stands (the single path will Range-continue from the same bytes),
     * and one that cannot be resolved at all is left alone — the single
     * path restarts honestly from zero instead of switching on a guess.
     * Only a copy PROVEN non-resumable yields to a resumable runner-up.
     * True when the row was switched; false when nothing changed.
     */
    internal suspend fun switchIfCurrentNotResumable(id: String): Boolean = withContext(Dispatchers.IO) {
        val entry = load().firstOrNull { it.id == id } ?: return@withContext false
        if (entry.backupHandles.isEmpty() || entry.bytesDownloaded <= 0L) return@withContext false
        val current = runCatching { apiProvider.current().resolveStream(entry.handle, "0") }.getOrNull()
        if (current == null || !current.success) return@withContext false
        if (current.resumable == true) return@withContext false
        switchToResumableBackup(id)
    }

    /**
     * 7 Dec 2026 (build 2817): a resume against a copy whose upstream
     * ignores Range restarts from zero — the probe says so, and the single
     * connection then gets a 200 to its own Range request. When the row
     * still has runner-ups, switch it to the first one whose descriptor
     * says resumable (the server's own Range measurement, proven to agree
     * with a live Range probe) and restart on that copy, from zero on the
     * new file but resumable thereafter. Unlike [reResolveAndRequeue] this
     * does NOT start the service: the caller is the service itself, already
     * driving this id, and it re-runs the download inline. The switch
     * consumes the winning backup, so repeated switches terminate.
     */
    internal suspend fun switchToResumableBackup(id: String): Boolean = withContext(Dispatchers.IO) {
        val entry = load().firstOrNull { it.id == id } ?: return@withContext false
        if (entry.backupHandles.isEmpty()) return@withContext false
        val baseUrl = runCatching { apiProvider.currentBaseUrl() }.getOrNull() ?: return@withContext false
        for ((index, backup) in entry.backupHandles.take(MAX_SWITCH_BACKUP_TRIES).withIndex()) {
            val meta = runCatching { apiProvider.current().resolveStream(backup, "0") }.getOrNull()
            if (meta == null || !meta.success || meta.streamId == null) continue
            // Defect C (8 Dec 2026): the same band check as enqueue — a
            // backup whose resolve substitutes a same-quality copy is the
            // resume-switch the viewer asked for, so it stands; one that
            // substitutes a different quality is skipped, never switched
            // to. A row with no stored band (enqueued before the field
            // existed) keeps the strict rule: any substitution is refused.
            if (!meta.substitutionAcceptableFor(backup, entry.band)) continue
            if (meta.resumable != true) continue
            if (videoMime(meta.mimeType, meta.kind) == null) continue
            // A Mega ciphertext copy needs its own decrypting proxy, which
            // is per-process; a switch must not hijack it mid-download.
            if (meta.decrypt?.lowercase() == "aes-ctr") continue
            val downloadUrl = withVipPass(
                downloadRedirectUrl(baseUrl, backup),
                syncAccountRepository.currentVipPass(),
            )
            // Restart from zero on the new copy: the fresh resolve may name
            // a different file, and resetResume clears the segment journal,
            // whose ranges describe bytes of a download that no longer exists.
            // The old copy rides along last — a download that completes beats none.
            resetResume(id)
            update(id) {
                it.copy(
                    url = downloadUrl,
                    handle = backup,
                    backupHandles = entry.backupHandles.drop(index + 1) + entry.handle,
                    state = DeviceDownloadState.QUEUED,
                    bytesTotal = meta.fileSizeBytes?.takeIf { size -> size > 0 } ?: it.bytesTotal,
                    error = null,
                    errorKind = null,
                    attempts = RetryPolicy.nextAttempt(it.attempts),
                )
            }
            return@withContext true
        }
        false
    }

    fun requestRemove(id: String) {
        val current = load().firstOrNull { it.id == id } ?: return
        if (current.state == DeviceDownloadState.READY ||
            current.state == DeviceDownloadState.FAILED ||
            current.state == DeviceDownloadState.PAUSED
        ) {
            deleteOutput(current)
            removeEntry(id)
        } else {
            // An active writer must close its stream before the file is deleted.
            DownloadService.cancel(context, id)
        }
    }

    internal fun entity(id: String): DeviceDownloadEntity? =
        load().firstOrNull { it.id == id }

    internal fun markRunning(id: String, downloaded: Long, total: Long) {
        updateInMemory(id) {
            if (it.state == DeviceDownloadState.PAUSED ||
                it.state == DeviceDownloadState.FAILED ||
                it.state == DeviceDownloadState.READY
            ) {
                it
            } else {
                it.copy(
                    state = DeviceDownloadState.DOWNLOADING,
                    bytesDownloaded = downloaded,
                    bytesTotal = if (total > 0) total else it.bytesTotal,
                )
            }
        }
    }

    internal fun markProgress(id: String, downloaded: Long, total: Long) {
        // Rolling speed over the last five progress ticks (~250 ms apart):
        // the Downloads row and the notification read the same rate, and a
        // stalled transfer reads as "calculating" instead of a frozen ETA.
        // Computed before markRunning emits, so the row never lags a tick.
        val samples = speedSamples.getOrPut(id) { ArrayDeque() }
        samples.addLast(downloaded to SystemClock.elapsedRealtime())
        while (samples.size > 5) samples.removeFirst()
        val speed = DownloadSpeed.estimateBytesPerSec(samples.toList())
        liveRates[id] = speed to DownloadSpeed.etaSeconds(
            total.takeIf { it > 0 }, downloaded, speed,
        )
        // D11: the stall clock — the last instant this download's byte count
        // actually moved. A tick that arrives with the same count does not
        // reset it; only real movement does.
        val nowMs = System.currentTimeMillis()
        val prev = lastBytesChange[id]
        if (prev == null || prev.first != downloaded) {
            lastBytesChange[id] = downloaded to nowMs
        }
        markRunning(id, downloaded, total)
        val now = System.currentTimeMillis()
        if (now - (persistedAt[id] ?: 0L) >= PROGRESS_FLUSH_MS) {
            persistedAt[id] = now
            persist(currentEntities())
        }
    }

    /** Drop a download's live rate when it stops moving, so a stale speed never shows. */
    private fun dropLiveRate(id: String) {
        speedSamples.remove(id)
        liveRates.remove(id)
        lastBytesChange.remove(id)
    }

    /**
     * Screenshot pass 2 (30 Nov 2026): a pause carries its cause. [pauseKind]
     * names it when the caller knows it (the ACTION_PAUSE handler passes
     * [DeviceDownloadPauseKind.USER]); null means the job died on its own —
     * a cancellation the user never tapped — except that a row the user
     * already paused keeps USER: the pause handler stamps USER and then
     * cancels the job, and the cancelled job's own catch runs this same
     * function a moment later. A catch that overwrote USER with STOPPED
     * would lie about a tap the viewer made.
     */
    internal fun markPaused(id: String, downloaded: Long, pauseKind: String? = null) {
        dropLiveRate(id)
        update(id) {
            it.copy(
                state = DeviceDownloadState.PAUSED,
                bytesDownloaded = downloaded,
                error = null,
                errorKind = null,
                pauseKind = pauseKind
                    ?: it.pauseKind?.takeIf { it == DeviceDownloadPauseKind.USER }
                    ?: DeviceDownloadPauseKind.STOPPED,
            )
        }
    }

    internal fun markFailed(
        id: String,
        downloaded: Long,
        total: Long,
        reason: String = "Download stopped before it finished.",
        errorKind: String? = null,
    ) {
        dropLiveRate(id)
        update(id) {
            // 3 Dec 2026 (Doraemon): a failure racing a user pause must
            // not overwrite PAUSED with FAILED — the viewer asked for a
            // pause, and the row must stay paused. A pause is a decision,
            // not a state a racing socket error gets to undo; only a
            // resume (which re-queues the row first) may leave PAUSED.
            if (it.state == DeviceDownloadState.PAUSED) it
            else it.copy(
                state = DeviceDownloadState.FAILED,
                bytesDownloaded = downloaded,
                bytesTotal = if (total > 0) total else it.bytesTotal,
                error = reason,
                errorKind = errorKind,
            )
        }
    }

    /**
     * R3: a download that ended with some segments done and some missing.
     * The bytes and the segment journal stay exactly where they are — a
     * Resume retries only the missing segments — and the file is NEVER
     * marked READY. The reason names how many parts are missing, so the row
     * can say it instead of hiding it.
     */
    internal fun markPartial(
        id: String,
        downloaded: Long,
        total: Long,
        reason: String,
        errorKind: String? = null,
    ) {
        dropLiveRate(id)
        update(id) {
            it.copy(
                state = DeviceDownloadState.PARTIAL,
                bytesDownloaded = downloaded,
                bytesTotal = if (total > 0) total else it.bytesTotal,
                error = reason,
                errorKind = errorKind,
            )
        }
    }

    /** Persist a segment journal (R3) — the resume proof for one download id. */
    internal fun saveSegmentJournal(id: String, journal: SegmentJournal) {
        prefs.edit().putString(KEY_SEGMENTS + id, journal.encode()).apply()
    }

    /** The stored segment journal for one download id, or null when absent or corrupt. */
    internal fun loadSegmentJournal(id: String): SegmentJournal? =
        SegmentJournal.decode(prefs.getString(KEY_SEGMENTS + id, null))

    /** Drop a segment journal — the download finished, failed hard, or was removed. */
    internal fun clearSegmentJournal(id: String) {
        prefs.edit().remove(KEY_SEGMENTS + id).apply()
    }

    /**
     * HLS-to-file (9 Dec 2026): persist the playlist-signature resume proof for one
     * download id — the signature + next segment + bytes (see [HlsFileCheckpoint]).
     * The service saves it after every segment, so a pause, kill, or reboot resumes
     * from the next un-fetched segment, never from zero.
     */
    internal fun saveHlsFileCheckpoint(id: String, checkpoint: HlsFileCheckpoint) {
        prefs.edit().putString(KEY_HLS_FILE + id, checkpoint.encode()).apply()
    }

    /** The stored HLS-file checkpoint for one download id, or null when absent or corrupt. */
    internal fun loadHlsFileCheckpoint(id: String): HlsFileCheckpoint? =
        HlsFileCheckpoint.decode(prefs.getString(KEY_HLS_FILE + id, null))

    /** Drop an HLS-file checkpoint — the download finished, failed hard, or was removed. */
    internal fun clearHlsFileCheckpoint(id: String) {
        prefs.edit().remove(KEY_HLS_FILE + id).apply()
    }

    /**
     * HLS-to-file (9 Dec 2026): rename a finished HLS-file row to its real container —
     * the enqueue-time name is provisional `.mp4` (the container is only known once the
     * playlist is read), and a playlist with no `#EXT-X-MAP` init segment lands as `.ts`.
     * The service renames the MediaStore row to match; this keeps the ledger honest.
     */
    internal fun updateHlsFileContainer(id: String, fileName: String, mimeType: String) {
        update(id) { it.copy(fileName = fileName, mimeType = mimeType) }
    }

    internal fun markReady(id: String, downloaded: Long, total: Long, localUri: String) {
        dropLiveRate(id)
        update(id) {
            it.copy(
                state = DeviceDownloadState.READY,
                bytesDownloaded = downloaded,
                // 9 Dec 2026 (unknown-size completion, G6): a download
                // that completed with no declared total lands with its
                // final size set to the actual bytes — the AirFlix shape —
                // so the row reads "450 MB · 100%" instead of "0 / 0".
                // A known total still wins, exactly as before.
                bytesTotal = if (total > 0) total else downloaded,
                localUri = localUri,
                error = null,
                errorKind = null,
            )
        }
        persistedAt.remove(id)
    }

    /** Smart downloader: record how many bytes of this row came from watched cache bytes. */
    internal fun markReused(id: String, reusedBytes: Long) {
        update(id) { it.copy(reusedBytes = reusedBytes) }
    }

    internal fun setOutputUri(id: String, uri: String) {
        update(id) { it.copy(localUri = uri) }
    }

    /** Drops the resume offset when the destination cannot append; bytes restart from zero. */
    internal fun resetResume(id: String) {
        // A restart from zero invalidates the segment journal too: its ranges
        // describe bytes of a download that no longer exists.
        clearSegmentJournal(id)
        // HLS-to-file (9 Dec 2026): a restart from zero invalidates the playlist-signature
        // checkpoint too — its segment index names bytes of a playlist that no longer exists.
        clearHlsFileCheckpoint(id)
        // Smart downloader: a restart from zero discards the reused bytes
        // as well — they are no longer in the file.
        update(id) { it.copy(bytesDownloaded = 0L, reusedBytes = 0L) }
    }

    internal fun nextQueued(): DeviceDownloadEntity? =
        load().firstOrNull { it.state == DeviceDownloadState.QUEUED }

    /**
     * Data Saver mode (Dec 2026): the next QUEUED row outside [excluded] —
     * the queue pump's way of skipping downloads deferred to Wi-Fi while
     * the phone is on mobile data, without looping on the deferred row.
     */
    internal fun nextQueuedExcluding(excluded: Set<String>): DeviceDownloadEntity? =
        load().firstOrNull { it.state == DeviceDownloadState.QUEUED && it.id !in excluded }

    internal fun removeEntry(id: String) {
        val remaining = load().filterNot { it.id == id }
        persistedAt.remove(id)
        dropLiveRate(id)
        clearSegmentJournal(id)
        clearHlsFileCheckpoint(id)
        persist(remaining)
        emit(remaining)
    }

    internal fun deleteOutput(entity: DeviceDownloadEntity) {
        val raw = entity.localUri?.takeIf { it.isNotBlank() } ?: return
        val uri = runCatching { Uri.parse(raw) }.getOrNull() ?: return
        when (uri.scheme?.lowercase(Locale.ROOT)) {
            "content" -> runCatching { context.contentResolver.delete(uri, null, null) }
            "file" -> uri.path?.let { runCatching { File(it).delete() } }
        }
    }

    private fun update(id: String, transform: (DeviceDownloadEntity) -> DeviceDownloadEntity) {
        val updated = load().map { if (it.id == id) transform(it) else it }
        persist(updated)
        emit(updated)
    }

    /**
     * Progress is held in memory and flushed at a human pace, so durability must not be a lie:
     * the memory snapshot itself has to advance, or every throttled `persist(currentEntities())`
     * rewrites the stale pre-download state and a resumed download restarts from zero bytes.
     * That made this the ONLY writer that keeps a running byte count durable — every state an
     * entity can carry (DOWNLOADING included) is therefore what the boot normalization and the
     * pause handler will actually find in the store.
     */
    @Synchronized
    private fun updateInMemory(id: String, transform: (DeviceDownloadEntity) -> DeviceDownloadEntity) {
        val updated = currentEntities().map { if (it.id == id) transform(it) else it }
        memory = updated
        emit(updated)
    }

    private var memory: List<DeviceDownloadEntity>? = null

    @Synchronized
    private fun currentEntities(): List<DeviceDownloadEntity> {
        memory?.let { return it }
        return load().also { memory = it }
    }

    @Synchronized
    private fun persist(entries: List<DeviceDownloadEntity>) {
        memory = entries
        prefs.edit().putString(KEY_ENTRIES, gson.toJson(entries)).apply()
    }

    @Synchronized
    private fun load(): List<DeviceDownloadEntity> {
        memory?.let { return it }
        val raw = prefs.getString(KEY_ENTRIES, null) ?: return emptyList()
        val entries = runCatching {
            gson.fromJson(raw, Array<DeviceDownloadEntity>::class.java)?.toList().orEmpty()
        }.getOrDefault(emptyList())
        // 1-23 hardening: Gson returns null for an unknown `state` string
        // (an enum value from another build), and a null state crashes toUi()
        // — Kotlin's non-null check fires when the row is rebuilt for the UI —
        // during Hilt init, before any frame. Drop poisoned rows here, so one
        // bad row can never crash a cold start; the file itself survives in
        // Movies/RaddStream and can be re-downloaded. The next persist writes
        // the clean list back, so the poison does not survive a restart.
        val clean = dropNullStateRows(entries)
        memory = clean
        return clean
    }

    /**
     * 1-23 hardening: Gson writes null into a non-null enum field for an
     * unknown name (it allocates the entity without calling the constructor,
     * so no null check ever fires at parse time) — the comparison below is
     * the only thing standing between a poisoned row and a cold-start
     * crash, which is why it is here despite the type saying non-null.
     */
    @Suppress("SENSELESS_COMPARISON")
    private fun dropNullStateRows(entries: List<DeviceDownloadEntity>): List<DeviceDownloadEntity> =
        entries.filter { it.state != null }

    private fun emit(entries: List<DeviceDownloadEntity>) {
        _downloads.value = entries
            .sortedByDescending { it.enqueuedAt }
            .map { it.toUi() }
    }

    private fun DeviceDownloadEntity.toUi(): DeviceDownload = DeviceDownload(
        id = id,
        title = title.ifBlank { "Video" },
        printLabel = printLabel,
        state = state,
        bytesDownloaded = bytesDownloaded,
        bytesTotal = bytesTotal,
        localUri = localUri,
        handle = handle,
        mimeType = mimeType,
        fileName = fileName,
        bytesPerSec = liveRates[id]?.first ?: 0L,
        etaSeconds = liveRates[id]?.second,
        // Phase 4 (Downloads #5): the failure reason is mapped from the
        // stable kind, never the stored string — the stored string can hold
        // raw backend words ("HTTP 404", byte counts, content types) and
        // must never reach the screen. A PARTIAL row keeps its stored
        // sentence when no kind maps: it is constructed ("3 of 4 parts did
        // not finish."), never an exception message, and it is the one thing
        // the viewer needs to decide on a retry.
        failureReason = when (state) {
            DeviceDownloadState.FAILED -> deviceFailureReasonFor(errorKind)
            DeviceDownloadState.PARTIAL -> deviceFailureReasonFor(errorKind) ?: error
            else -> null
        },
        errorKind = errorKind,
        attempts = attempts,
        // D11: stalled only while actually downloading — a paused row keeps
        // its last mark out of the picture (dropLiveRate cleared it), and a
        // row that never moved reads as starting, not stalled.
        stalled = state == DeviceDownloadState.DOWNLOADING &&
            lastBytesChange[id]?.let { (movedBytes, movedAt) ->
                movedBytes == bytesDownloaded &&
                    System.currentTimeMillis() - movedAt > DOWNLOAD_STALL_AFTER_MS
            } ?: false,
        // D10: the poster the enqueue site knew — null for old rows and
        // poster-less enqueues, which keep the initials tile.
        posterUrl = posterUrl,
        // Screenshot pass 2 (30 Nov 2026): why the row is paused — null
        // for old rows, which keep the generic pause line.
        pauseKind = pauseKind,
        // Defect C (8 Dec 2026): the band the row was enqueued for.
        band = band,
        // Smart downloader (8 Dec 2026): bytes reused from watched cache.
        reusedBytes = reusedBytes,
    )

    /** Live (speed, ETA) per download, for the foreground notification. */
    internal fun liveRate(id: String): Pair<Long, Long?>? = liveRates[id]

    private fun videoMime(declared: String?, kind: String?): String? {
        val mime = declared?.trim()?.lowercase(Locale.ROOT).orEmpty()
        if ("mpegurl" in mime || "mp2t" in mime) return null
        if (mime.startsWith("video/")) {
            return when {
                "matroska" in mime -> "video/x-matroska"
                "webm" in mime -> "video/webm"
                "x-msvideo" in mime -> "video/x-msvideo"
                else -> "video/mp4"
            }
        }
        if ("matroska" in mime) return "video/x-matroska"
        if (mime.isBlank() || mime == "application/octet-stream") {
            // A direct/resolve/download handle is a byte endpoint; "external" without a video
            // mime is a landing page, and saving HTML under a video name helps nobody.
            // 3 Dec 2026 (inventory 1-1): the stream descriptor speaks "url" — and a
            // banked row stores "file" — for the same byte endpoint, so both join
            // the set. Without them every octet-stream download tap refused with
            // "a web page or a segmented playlist" and never reached /api/v1/download.
            // The refusal still holds for anything outside this set, and the
            // completion gate still judges the actual Content-Type after redirects.
            return if (kind in setOf("direct", "resolve", "download", "url", "file")) "video/mp4" else null
        }
        return null
    }

    private fun extensionFor(mime: String): String = when (mime) {
        "video/x-matroska" -> "mkv"
        "video/webm" -> "webm"
        "video/x-msvideo" -> "avi"
        else -> "mp4"
    }

    /**
     * Verified-only downloads (Dec 2026): a prepare answer's own filename,
     * used verbatim — the server already sanitized it, so the only
     * adjustments are the same ones the derived name gets: illegal
     * characters stripped (a no-op on a properly sanitized name), the stem
     * capped at [MAX_NAME_CHARS] with the extension kept, and a " (2)"
     * suffix when another entry already owns the name — a verbatim name
     * must never overwrite a different file.
     */
    private fun verbatimFileName(
        name: String,
        existing: List<DeviceDownloadEntity>,
    ): String {
        val sanitized = sanitize(name)
        val dot = sanitized.lastIndexOf('.')
        val stem = (if (dot > 0) sanitized.substring(0, dot) else sanitized)
            .take(MAX_NAME_CHARS)
        val ext = if (dot > 0) sanitized.substring(dot) else ""
        val used = existing.map { it.fileName }.toSet()
        var candidate = "$stem$ext"
        var suffix = 2
        while (candidate in used) {
            candidate = "$stem ($suffix)$ext"
            suffix++
        }
        return candidate
    }

    private fun uniqueFileName(
        title: String,
        printLabel: String,
        extension: String,
        existing: List<DeviceDownloadEntity>,
    ): String {
        val base = sanitize("$title${if (printLabel.isNotBlank()) " [$printLabel]" else ""}")
            .ifBlank { "video" }
            .take(MAX_NAME_CHARS)
        val used = existing.map { it.fileName }.toSet()
        var candidate = "$base.$extension"
        var suffix = 2
        while (candidate in used) {
            candidate = "$base ($suffix).$extension"
            suffix++
        }
        return candidate
    }

    private fun sanitize(value: String): String =
        value.replace(Regex("""[\\/:*?"<>|\u0000-\u001F]"""), "_")
            .trim()
            .trim('.')

    private companion object {
        const val PREFS_NAME = "radd_device_downloads"
        const val KEY_ENTRIES = "entries"
        const val KEY_SEGMENTS = "segments:"
        const val KEY_HLS_FILE = "hlsfile:"
        const val MAX_NAME_CHARS = 80
        const val PROGRESS_FLUSH_MS = 1_000L
    }
}

/**
 * Recovers interrupted transfers after a crash, kill, or device restart.
 * Any task in DOWNLOADING is moved to QUEUED so the service can continue it.
 */
internal fun recoverInterruptedEntries(
    entries: List<DeviceDownloadEntity>,
): Pair<List<DeviceDownloadEntity>, Boolean> {
    var changed = false
    val updated = entries.map {
        if (it.state == DeviceDownloadState.DOWNLOADING) {
            changed = true
            it.copy(state = DeviceDownloadState.QUEUED)
        } else {
            it
        }
    }
    return updated to changed
}
