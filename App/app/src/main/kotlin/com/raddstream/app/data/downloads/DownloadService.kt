package com.raddstream.app.data.downloads

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.IBinder
import android.os.SystemClock
import android.provider.MediaStore
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.raddstream.app.MainActivity
import com.raddstream.app.brand.Brand
import com.raddstream.app.data.DataUsageTracker
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.cache.CacheCoordinator
import com.raddstream.app.data.cache.ConnectivityProbe
import com.raddstream.app.data.cache.KeepIdentity
import com.raddstream.app.data.cache.NetworkClass
import com.raddstream.app.data.cache.ReuseDecision
import com.raddstream.app.data.cache.SmartDownloadAdoption
import com.raddstream.app.diagnostics.DiagnosticsBus
import com.raddstream.app.diagnostics.DiagnosticsSeverity
import com.raddstream.app.http.CookieSessionStore
import com.raddstream.app.http.UrlHeaderRegistry
import com.raddstream.app.http.applyPerItemHeaders
import com.raddstream.app.http.harvestFrom
import com.raddstream.app.network.diagnosticsTimingInterceptor
import dagger.hilt.android.AndroidEntryPoint
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import javax.inject.Inject
import kotlin.coroutines.coroutineContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.Call
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/**
 * Phase 4 (Downloads #5): a non-2xx answer from our own download endpoint,
 * typed so the failure kind rides with the failure instead of a bare
 * `IOException("HTTP ${code}")` whose message would end up painted on the
 * Downloads row. The message stays as the stored diagnostic; the screen
 * never sees it.
 */
internal class DownloadHttpException(val code: Int) : IOException("HTTP $code")

/** True when an HTTP code is worth one more try: 429, or any 5xx. */
internal fun isTransientHttpCode(code: Int): Boolean = code == 429 || code in 500..599

/**
 * 7 Dec 2026 (flaky failed-load retry): the single connection's first
 * request, retried on a transient failure. The download's first request
 * used to get no retry at all — one dropped connection failed the whole
 * download at 0 bytes (the build-2829 device proof: second tap, row
 * Queued at 0% then FAILED). The retry covers only the initial execute,
 * before any byte is read, so a resume's offset is never at risk; a
 * terminal code (404/410/403/…) fails at once, exactly as before, and a
 * pause still cancels (the delay is cancellable, and a cancelled call
 * surfaces as CancellationException). Returns the (call, response) of
 * the successful attempt: the call stays the caller's to track through
 * the body read, and the response stays open for the caller to consume.
 * A failed attempt's call is handed to [onFailedAttempt] first, so the
 * caller can untrack it before the next try.
 */
internal suspend fun executeFirstFetchWithRetry(
    newCall: () -> Call,
    maxAttempts: Int = MAX_SEGMENT_RETRIES,
    backoffMs: (attempt: Int) -> Long = { attempt -> SegmentedDownloader.defaultBackoffMs(attempt, null) },
    onFailedAttempt: ((Call) -> Unit)? = null,
): Pair<Call, Response> {
    var attempt = 0
    while (true) {
        coroutineContext.ensureActive()
        val call = newCall()
        try {
            val response = call.executeCancellable()
            if (response.isSuccessful) return call to response
            val code = response.code
            response.close()
            throw DownloadHttpException(code)
        } catch (ce: CancellationException) {
            onFailedAttempt?.invoke(call)
            throw ce
        } catch (e: DownloadHttpException) {
            onFailedAttempt?.invoke(call)
            if (!isTransientHttpCode(e.code) || ++attempt > maxAttempts) throw e
        } catch (io: IOException) {
            onFailedAttempt?.invoke(call)
            if (++attempt > maxAttempts) throw io
        }
        delay(backoffMs(attempt))
    }
}

/**
 * The one writer of public downloads. A foreground service is used instead of
 * `DownloadManager` because the platform's public API has no pause/resume (only remove),
 * while the requirement is an honest pause that keeps its bytes.
 *
 * Every request goes to our own `/api/v1/download?id=<handle>` endpoint; OkHttp follows the
 * 302, so the upstream location never reaches this process. Bytes land in
 * `Movies/RaddStream/` — through MediaStore on Android 10+, through the public directory on
 * older devices. The notification carries real progress and Pause / Resume / Cancel.
 */
@AndroidEntryPoint
class DownloadService : Service() {

    @Inject lateinit var repo: DeviceDownloadsRepository

    @Inject lateinit var connectivityProbe: ConnectivityProbe

    /** Smart downloader (8 Dec 2026): pins watched bytes and drops the adopted cache task. */
    @Inject lateinit var cacheCoordinator: CacheCoordinator

    /** Smart downloader (8 Dec 2026): decides whether a download reuses watched bytes. */
    @Inject lateinit var adoption: SmartDownloadAdoption

    // Data Saver mode (Dec 2026): the app-wide usage tracker (counts
    // downloaded bytes) and the settings store (the deferred-to-Wi-Fi set).
    @Inject lateinit var dataUsageTracker: DataUsageTracker

    @Inject lateinit var serverSettingsRepository: ServerSettingsRepository

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val queue = ArrayDeque<String>()
    private var activeId: String? = null
    private var job: Job? = null
    private var foreground = false

    // Data Saver mode (Dec 2026): the ids deferred to Wi-Fi, mirrored in
    // memory so the synchronous queue pump can check them without a
    // DataStore read on the hot path. Replaced atomically; never mutated.
    @Volatile private var deferredIds: Set<String> = emptySet()

    /**
     * The in-flight OkHttp calls per download (3 Dec 2026, Doraemon):
     * the single connection plus every parallel segment call. A pause
     * cancels them all, so `job.cancel()` actually aborts a blocked
     * socket read instead of letting buffered data drain for seconds
     * after the tap. A set per id because the segmented path runs
     * several calls at once; a ConcurrentHashMap because the pause
     * handler (main thread) and the fetchers (IO) touch it together.
     */
    private val activeCalls = ConcurrentHashMap<String, MutableSet<Call>>()

    private fun trackCall(id: String, call: Call, active: Boolean) {
        if (active) {
            activeCalls.computeIfAbsent(id) {
                ConcurrentHashMap.newKeySet()
            }.add(call)
        } else {
            activeCalls[id]?.remove(call)
        }
    }

    private fun cancelActiveCalls(id: String) {
        activeCalls.remove(id)?.forEach { runCatching { it.cancel() } }
    }

    private val client = OkHttpClient.Builder()
        .followRedirects(true)
        .followSslRedirects(true)
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        // Chunk 2 (2026-11-29, D-GAP-3): the download pull is a network
        // call like any other — the same debug-only timing interceptor
        // as the catalog client. Null (release) adds nothing.
        .apply { diagnosticsTimingInterceptor()?.let { addInterceptor(it) } }
        .build()

    private val notifications by lazy {
        getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
    }

    override fun onCreate() {
        super.onCreate()
        // Data Saver mode (Dec 2026): keep the deferred-to-Wi-Fi set in
        // memory so pump() can check it synchronously. A Wi-Fi arrival
        // wakes the queue through the Application trigger (see
        // RaddStreamApplication), which re-starts this service.
        scope.launch {
            serverSettingsRepository.deferredDownloads.collect { deferredIds = it }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Video downloads",
                NotificationManager.IMPORTANCE_LOW,
            ).apply {
                description = "Progress for videos saved to Movies/RaddStream."
                setShowBadge(false)
            }
            notifications.createNotificationChannel(channel)
        }
    }

    /**
     * G9 / A-17 (9 Dec 2026): every ledger touch in this entry point runs
     * on the service's IO scope, never on the main thread that delivers
     * the intent. `onStartCommand` runs on the main thread, and the
     * ledger parse (SharedPreferences read + Gson parse of the whole
     * download ledger) was the only main-thread I/O the download path
     * had left — the download itself was already `Dispatchers.IO`. What
     * stays on the main thread is in-memory only: the queue add/remove
     * (which is also the duplicate guard — a second start for the same
     * id sees it in the queue synchronously and is dropped) and, for a
     * cancel, the call/job cancel that stops bytes at once. Everything
     * that reads or writes the ledger — `ensureForeground` (it reads
     * the entry to build the notification), `pump`, the pause stamp,
     * the cancel cleanup, the redelivered-intent resume — runs in
     * `scope`, in the same order it ran synchronously before.
     *
     * Ordering the pause keeps: the USER stamp lands before the job is
     * cancelled, so the cancelled job's own catch re-marks with the
     * exact byte count while preserving USER (see `downloadSingle`'s
     * catch) — cancelling first and stamping after would let the catch
     * stamp STOPPED with the exact count and the handler then
     * overwrite it with the throttled snapshot, losing the resume
     * offset. That is why the call cancel moves into the launch too,
     * after the stamp, instead of staying on the main thread.
     */
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val id = intent?.getStringExtra(EXTRA_ID).orEmpty()
        when (intent?.action) {
            ACTION_START -> if (id.isNotBlank()) {
                if (activeId != id && !queue.contains(id)) queue.addLast(id)
                scope.launch {
                    ensureForeground(id)
                    pump()
                }
            }

            // Data Saver mode (Dec 2026): tap-to-override — the viewer
            // chose to spend mobile data on this download now. Clear the
            // deferral in-memory FIRST, so pump() sees it at once (a
            // DataStore-only clear would race the pump and the tap would
            // look dead), then persist the clear and start it.
            ACTION_START_NOW -> if (id.isNotBlank()) {
                deferredIds = deferredIds - id
                scope.launch { serverSettingsRepository.clearDownloadDeferral(id) }
                if (activeId != id && !queue.contains(id)) queue.addLast(id)
                scope.launch {
                    ensureForeground(id)
                    pump()
                }
            }

            ACTION_PAUSE -> if (id.isNotBlank()) {
                queue.remove(id)
                scope.launch {
                    val current = repo.entity(id)
                    if (current != null) {
                        // Screenshot pass 2 (30 Nov 2026): this is the user's
                        // own Pause tap (notification action) — the cause is
                        // USER. The cancelled job's catch re-marks the row a
                        // moment later and preserves it (see markPaused).
                        repo.markPaused(id, current.bytesDownloaded, DeviceDownloadPauseKind.USER)
                        notifyPaused(current)
                    }
                    // 3 Dec 2026: cancelling the job alone does NOT abort a
                    // blocked socket read — the fetchers block in OkHttp, not
                    // in a suspend point. Cancel the in-flight calls first so
                    // the read throws at once, then cancel the job.
                    cancelActiveCalls(id)
                    if (activeId == id) job?.cancel()
                    finishIfIdle()
                }
            }

            ACTION_CANCEL -> if (id.isNotBlank()) {
                queue.remove(id)
                // 3 Dec 2026: cancelling the job alone does NOT abort a
                // blocked socket read — the fetchers block in OkHttp, not
                // in a suspend point. Cancel the in-flight calls first so
                // the read throws at once, then cancel the job.
                cancelActiveCalls(id)
                if (activeId == id) job?.cancel()
                scope.launch {
                    repo.entity(id)?.let { repo.deleteOutput(it) }
                    deleteSegmentTemp(id)
                    repo.removeEntry(id)
                    // Data Saver mode (Dec 2026): a cancelled download stops
                    // being deferred — a stale id would wake the service for
                    // nothing on the next Wi-Fi arrival.
                    serverSettingsRepository.clearDownloadDeferral(id)
                    finishIfIdle()
                }
            }

            null -> {
                // A restart by the system with redelivered state: recover unfinished tasks and pump.
                scope.launch {
                    repo.autoResumeInterrupted()
                    repo.nextQueued()?.let { queue.addLast(it.id) }
                    pump()
                }
            }
        }
        return START_REDELIVER_INTENT
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    /**
     * Data Saver mode (Dec 2026): a download deferred to Wi-Fi waits while
     * the phone is not on Wi-Fi. On Wi-Fi it starts like any other — the
     * deferral only holds it back on mobile data. A tap-to-override clears
     * the deferral, so it starts at once.
     */
    private fun isDeferredToWifi(id: String): Boolean =
        deferredIds.contains(id) && connectivityProbe.current() != NetworkClass.WIFI

    /**
     * The next QUEUED row that may start now. On Wi-Fi a deferred download
     * is startable; on mobile data it is skipped, so a queue of only
     * deferred downloads goes idle instead of looping pump → finishIfIdle.
     */
    private fun nextStartableQueued(): DeviceDownloadEntity? =
        if (connectivityProbe.current() == NetworkClass.WIFI) {
            repo.nextQueued()
        } else {
            repo.nextQueuedExcluding(deferredIds)
        }

    /**
     * Data Saver mode (Dec 2026): whether this download must wait for
     * Wi-Fi. Wi-Fi-only on + not on Wi-Fi + nothing downloaded yet (a NEW
     * download). A resume (bytes already on disk) is never deferred.
     * Fails closed (defers) when the stored switch cannot be read.
     */
    private suspend fun shouldDeferToWifi(entry: DeviceDownloadEntity): Boolean {
        if (entry.bytesDownloaded > 0L) return false
        val wifiOnly = runCatching {
            serverSettingsRepository.wifiOnlyDownloads.first()
        }.getOrDefault(true)
        if (!wifiOnly) return false
        return connectivityProbe.current() != NetworkClass.WIFI
    }

    private fun pump() {
        if (activeId != null) return
        val next = queue.firstOrNull {
            repo.entity(it)?.state == DeviceDownloadState.QUEUED && !isDeferredToWifi(it)
        } ?: run {
            finishIfIdle()
            return
        }
        queue.remove(next)
        activeId = next
        job = scope.launch {
            try {
                download(next)
            } finally {
                activeId = null
                job = null
                pump()
            }
        }
    }

    private suspend fun download(id: String): Unit = withContext(Dispatchers.IO) {
        val first = repo.entity(id) ?: return@withContext
        if (first.state != DeviceDownloadState.QUEUED) return@withContext

        // Smart downloader (8 Dec 2026): adopt bytes the viewer already
        // watched before any network fetch — a fresh download reuses the
        // cache prefix and only Range-fetches the rest. Only when nothing
        // is already on disk and no segment journal owns this id: a
        // journal's ranges describe bytes the segmented path already owns,
        // and adopting under it would orphan the seeded file.
        if (first.bytesDownloaded == 0L && repo.loadSegmentJournal(id) == null) {
            adoptWatchedBytes(id, first)
        }
        // Re-read: the adoption above re-pointed the entry at the public
        // file with the prefix as its byte count, and the flow below
        // resumes from that (the segmented branch stays shut because the
        // count is no longer zero).
        val entry = repo.entity(id) ?: first

        // Data Saver mode (Dec 2026): Wi-Fi preference — a NEW download the
        // viewer asked for on mobile data while Wi-Fi-only is on does not
        // start; it waits in the deferred set until Wi-Fi arrives (or the
        // viewer taps "Download now"). The check lives here, at the moment
        // bytes would actually begin, so a network flip between the tap
        // and the start is honoured either way. A resume is never
        // deferred: bytes already on disk are not re-fetched, and the
        // 7 Dec 2026 resume rule says the gate is for new downloads.
        if (shouldDeferToWifi(entry)) {
            // Update the in-memory mirror at once — the DataStore
            // collector confirms it a moment later, but pump() must see
            // the deferral NOW or it re-picks this entry and loops.
            deferredIds = deferredIds + id
            serverSettingsRepository.deferDownload(id)
            return@withContext
        }

        // HLS-to-file (9 Dec 2026): a segmented playlist the viewer chose to "Save as
        // file" — the HLS-file transfer owns this row from here, never the segmented
        // or single path below (both assume one byte-range file, and neither can read
        // a playlist). The adoption above is a no-op for it (HLS never adopts watched
        // bytes) and the Wi-Fi deferral above already ran, so a new HLS-file download
        // on mobile data waits for Wi-Fi exactly like any other device file.
        if (entry.hlsFile) {
            downloadHlsFile(id, entry)
            return@withContext
        }

        // R3: a file big enough to split, on unmetered Wi-Fi, goes segmented —
        // parallel Range segments with a per-segment resume journal. A host
        // that will not do Range falls back to the single connection below.
        // A single-connection resume offset (bytes already in the public
        // file, no journal) stays single: segmenting would throw the
        // head-start away and re-download from zero into a temp file.
        //
        // Resume rule (7 Dec 2026, build 2815 regression): a journal is
        // resume proof. A download that was already segmented resumes
        // segmented from the journal's own plan, whatever the network gate
        // says now — re-evaluating the gate on resume threw 837 MB away
        // when the network class flipped between the pause and the resume,
        // because the single path then found no bytes in the (never-created)
        // public file and restarted from zero. The gate is for NEW
        // downloads, not for abandoning bytes already on disk.
        val storedJournal = repo.loadSegmentJournal(id)
        val journal = storedJournal
            ?.takeIf { it.totalBytes == entry.bytesTotal && it.segments.isNotEmpty() }
        // The segmented attempt, when one runs, reports whether the upstream
        // supports Range. A fallback on a resume is the 2817 defect: the copy
        // ignores Range, so the single connection would restart from zero.
        // Try a resumable runner-up first; only when none exists does the
        // download restart, honestly, from zero (see downloadSingle).
        var fellBack = false
        if (journal != null) {
            when (downloadSegmented(id, entry, journal.segments.size)) {
                SegmentedOutcome.FallbackToSingle -> fellBack = true
                else -> return@withContext
            }
        } else {
            // A journal for a different total describes bytes of a file that
            // no longer exists — drop it so it can never seed a resume.
            if (storedJournal != null) repo.clearSegmentJournal(id)
            val segments = segmentCountFor(
                ConnectivityProbe.current(this@DownloadService),
                connectivityProbe.isMetered(),
                entry.bytesTotal,
            )
            if (segments >= 2 && entry.bytesDownloaded == 0L) {
                when (downloadSegmented(id, entry, segments)) {
                    SegmentedOutcome.FallbackToSingle -> fellBack = true
                    else -> return@withContext
                }
            }
        }
        if (fellBack) {
            val current = repo.entity(id) ?: entry
            if (current.bytesDownloaded > 0 && current.backupHandles.isNotEmpty() &&
                repo.switchToResumableBackup(id)
            ) {
                // The entry now names a resumable copy at zero bytes; run the
                // download again on it. Bounded: each switch consumes a backup.
                download(id)
                return@withContext
            }
            seedSingleFromJournal(id, current)
        }
        if (!fellBack) {
            // Lane 3 (7 Dec 2026): the resume the fallback never sees. A
            // resume with bytes and no journal runs no segmented attempt,
            // so fellBack stays false and the switch above never fires —
            // the row restarts from zero on a copy that ignores Range
            // (the 2820 device proof: 623 MB → 40 MB, 1.1 GB → 23 MB).
            // Resolve the current copy once; a proven non-resumable one
            // yields to a resumable runner-up, and the download re-runs
            // on it. A resumable current copy falls through to the
            // single path, which Range-continues from the same bytes.
            val current = repo.entity(id) ?: entry
            if (shouldAttemptResumeSwitch(fellBack, current.bytesDownloaded, current.backupHandles) &&
                repo.switchIfCurrentNotResumable(id)
            ) {
                download(id)
                return@withContext
            }
        }
        // Re-read: a seed above re-pointed the entry at the public file with
        // the prefix as its byte count, and downloadSingle resumes from that.
        downloadSingle(id, repo.entity(id) ?: entry)
    }

    /**
     * HLS-to-file (9 Dec 2026): save a segmented playlist as a real public file. The
     * transfer ([HlsFileDownloader]) fetches the playlist through our own download
     * redirector, follows it to the highest-bandwidth variant, decrypts AES-128 in
     * transit, and concatenates the segments into Movies/RaddStream. Progress is
     * segment-based (the playlist names no size): the service reports a running
     * estimate — bytes-so-far × total segments ÷ segments done — so the Detail lane,
     * the Downloads row and the notification all show real progress, never a stuck 0%.
     *
     * Resume is by playlist signature + segment index + file length: the checkpoint is
     * saved after every segment, so a pause, kill, or reboot continues from the next
     * un-fetched segment. A playlist that changed underneath (new signature) restarts
     * from zero — once, via [allowRestart] — never by appending foreign bytes.
     */
    private suspend fun downloadHlsFile(
        id: String,
        entry: DeviceDownloadEntity,
        allowRestart: Boolean = true,
    ): Unit = withContext(Dispatchers.IO) {
        var downloaded = entry.bytesDownloaded.coerceAtLeast(0L)
        var target: OutputTarget? = null
        var output: OutputStream? = null
        var written = downloaded
        var lastRecorded = downloaded
        try {
            target = prepareOutput(entry)
            repo.setOutputUri(id, target.uri.toString())
            // A resume is only safe when the stored offset is the destination's EXACT
            // length — the same rule as the single path, without its total-based half
            // (an HLS-file total is an estimate, so "downloaded >= total" proves
            // nothing here). A mismatch restarts from zero, honestly.
            val onDisk = outputLength(target)
            if (downloaded > 0 && onDisk >= 0 && onDisk != downloaded) {
                repo.resetResume(id)
                downloaded = 0L
                written = 0L
                lastRecorded = 0L
            }
            output = openOutput(target.uri, downloaded > 0)
            val out = output!!
            val sink = object : HlsFileSink {
                override fun length(): Long = written
                override fun append(bytes: ByteArray) {
                    out.write(bytes)
                    written += bytes.size
                }
            }
            val downloader = HlsFileDownloader(
                OkHttpHlsFileFetcher(id),
                // The header seam (fix #1): the per-stream headers this row was enqueued
                // with, from PlaybackInfo.httpHeaders — empty until #1 lands.
                HlsFileHeadersProvider { entry.httpHeaders },
            )
            val outcome = downloader.download(
                playlistUrl = entry.url,
                sink = sink,
                resume = repo.loadHlsFileCheckpoint(id),
                onProgress = { progress ->
                    val checkpoint = HlsFileCheckpoint(
                        progress.signature,
                        progress.nextSegmentIndex,
                        progress.bytesDownloaded,
                    )
                    repo.saveHlsFileCheckpoint(id, checkpoint)
                    val delta = progress.bytesDownloaded - lastRecorded
                    if (delta > 0L) {
                        dataUsageTracker.recordDownloaded(delta)
                        lastRecorded = progress.bytesDownloaded
                    }
                    val total = progress.estimatedTotalBytes ?: 0L
                    repo.markProgress(id, progress.bytesDownloaded, total)
                    notifyProgress(id, entry, progress.bytesDownloaded, total)
                },
            )
            when (outcome) {
                is HlsFileOutcome.Complete -> {
                    output?.flush()
                    output?.close()
                    output = null
                    val head = readHeadBytes(target.uri)
                    val isMp4 = containerHeadLooksLikeVideo(head)
                    val isTs = containerHeadLooksLikeTs(head)
                    if (!isMp4 && !isTs) {
                        repo.markFailed(
                            id, written, written,
                            "Saved file is not a playable video.",
                            errorKind = DeviceDownloadErrorKind.INCOMPLETE_FILE,
                        )
                        repo.entity(id)?.let { repo.deleteOutput(it) }
                        repo.resetResume(id)
                        repo.entity(id)?.let { notifyFailed(it, written, written) }
                        return@withContext
                    }
                    if (savedLengthMismatch(outputLength(target), written)) {
                        repo.markFailed(
                            id, written, written,
                            "Saved file is ${outputLength(target)} of $written bytes.",
                            errorKind = DeviceDownloadErrorKind.SAVE_FAILED,
                        )
                        repo.entity(id)?.let { repo.deleteOutput(it) }
                        repo.resetResume(id)
                        repo.entity(id)?.let { notifyFailed(it, written, written) }
                        return@withContext
                    }
                    // The enqueue-time name is provisional `.mp4`: a playlist with no
                    // `#EXT-X-MAP` init segment lands as `.ts`, so the MediaStore row
                    // (and the ledger) are renamed to the real container.
                    val finalMime = if (isTs) "video/mp2t" else "video/mp4"
                    var finalUri = target.uri
                    if (isTs && entry.fileName.endsWith(".mp4", ignoreCase = true)) {
                        val newName = entry.fileName.dropLast(4) + ".ts"
                        renameHlsFileOutput(target, newName, finalMime)?.let { renamed ->
                            finalUri = renamed
                            repo.updateHlsFileContainer(id, newName, finalMime)
                        }
                    }
                    if (!finalizeOutput(finalUri, finalMime)) {
                        repo.markFailed(
                            id, written, written,
                            "The download could not be saved.",
                            errorKind = DeviceDownloadErrorKind.SAVE_FAILED,
                        )
                        repo.entity(id)?.let { repo.deleteOutput(it) }
                        repo.resetResume(id)
                        repo.entity(id)?.let { notifyFailed(it, written, written) }
                        return@withContext
                    }
                    repo.markReady(id, written, written, finalUri.toString())
                    repo.clearHlsFileCheckpoint(id)
                    dataUsageTracker.flush()
                    serverSettingsRepository.clearDownloadDeferral(id)
                    notifyCompleted(entry.title)
                }
                HlsFileOutcome.StaleResume -> {
                    if (allowRestart) {
                        // The playlist changed underneath: restart once from zero. The
                        // fresh run opens the destination in "w" mode, truncating it.
                        repo.resetResume(id)
                        val fresh = repo.entity(id) ?: return@withContext
                        downloadHlsFile(id, fresh, allowRestart = false)
                    } else {
                        repo.markFailed(
                            id, written, 0L,
                            "This stream changed while saving it.",
                            errorKind = DeviceDownloadErrorKind.TRANSFER_FAILED,
                        )
                        repo.entity(id)?.let { notifyFailed(it, written, 0L) }
                    }
                }
                is HlsFileOutcome.Refused -> {
                    // Refused before any segment moved: nothing on disk is a download —
                    // drop the pending destination so no dangling row stays in
                    // Movies/RaddStream, and leave a clean FAILED row at 0 bytes.
                    repo.entity(id)?.let { repo.deleteOutput(it) }
                    repo.resetResume(id)
                    repo.markFailed(id, 0L, 0L, outcome.reason, errorKind = outcome.errorKind)
                    repo.entity(id)?.let { notifyFailed(it, 0L, 0L) }
                }
                is HlsFileOutcome.Failed -> {
                    // The checkpoint is the resume proof: the bytes and the journal stay
                    // exactly where they are, so a Resume continues from the next segment.
                    repo.markFailed(id, written, 0L, outcome.reason, errorKind = outcome.errorKind)
                    repo.entity(id)?.let { notifyFailed(it, written, 0L) }
                }
            }
        } catch (cancelled: CancellationException) {
            closeQuietly(output)
            // The coroutine owns the exact byte count it wrote, so its pause offset is
            // the only authoritative one — the same rule as the single path.
            if (repo.entity(id) != null) {
                repo.markPaused(id, written)
            }
            throw cancelled
        } catch (failure: Throwable) {
            closeQuietly(output)
            val now = repo.entity(id)
            if (now != null && now.state != DeviceDownloadState.PAUSED) {
                val reason = failure.message?.takeIf { it.isNotBlank() }
                    ?: "Download stopped before it finished."
                repo.markFailed(
                    id, written, 0L, reason,
                    errorKind = downloadFailureKind(failure),
                )
                notifyFailed(now, written, 0L, reason)
            }
        } finally {
            closeQuietly(output)
        }
    }

    /**
     * The OkHttp half of the HLS-file transfer: every playlist, segment, init and key
     * fetch goes through the service's client (which follows our redirector's 302), with
     * the per-stream headers on each request and the call tracked, so a pause cancels a
     * blocked read at once instead of draining it. Bodies are read capped — a playlist
     * over 4 MB or a segment over 64 MB throws [HlsFileLimitException] instead of
     * growing unbounded in memory.
     */
    private inner class OkHttpHlsFileFetcher(private val downloadId: String) : HlsFileFetcher {
        override suspend fun fetchText(url: String, headers: Map<String, String>): HlsFileTextFetch =
            withContext(Dispatchers.IO) {
                val call = client.newCall(buildHlsFileRequest(url, headers, null))
                    .also { trackCall(downloadId, it, true) }
                try {
                    val response = call.executeCancellable()
                    try {
                        val code = response.code
                        if (!response.isSuccessful) {
                            return@withContext HlsFileTextFetch(
                                "",
                                response.request.url.toString(),
                                code,
                            )
                        }
                        val body = response.body
                            ?: return@withContext HlsFileTextFetch(
                                "",
                                response.request.url.toString(),
                                code,
                            )
                        val bytes = readCapped(body.byteStream(), HLS_FILE_PLAYLIST_MAX_BYTES)
                        HlsFileTextFetch(
                            bytes.toString(Charsets.UTF_8),
                            response.request.url.toString(),
                            code,
                        )
                    } finally {
                        response.close()
                    }
                } finally {
                    trackCall(downloadId, call, false)
                }
            }

        override suspend fun fetchBytes(
            url: String,
            headers: Map<String, String>,
            range: LongRange?,
        ): HlsFileBytesFetch = withContext(Dispatchers.IO) {
            val call = client.newCall(buildHlsFileRequest(url, headers, range))
                .also { trackCall(downloadId, it, true) }
            try {
                val response = call.executeCancellable()
                try {
                    val code = response.code
                    if (!response.isSuccessful) {
                        return@withContext HlsFileBytesFetch(ByteArray(0), code)
                    }
                    val body = response.body
                        ?: return@withContext HlsFileBytesFetch(ByteArray(0), code)
                    HlsFileBytesFetch(readCapped(body.byteStream(), HLS_FILE_SEGMENT_MAX_BYTES), code)
                } finally {
                    response.close()
                }
            } finally {
                trackCall(downloadId, call, false)
            }
        }
    }

    private fun buildHlsFileRequest(url: String, headers: Map<String, String>, range: LongRange?): Request {
        val builder = Request.Builder()
            .url(url)
            .header("User-Agent", Brand.userAgent)
        // Per-stream headers ride after the default UA, so a stream's own User-Agent
        // wins — the AirFlix rule, and the fix #1 seam's contract.
        headers.forEach { (name, value) -> builder.header(name, value) }
        if (range != null) builder.header("Range", "bytes=${range.first}-${range.last}")
        return builder.build()
    }

    /** Read a body capped at [cap] bytes; over the cap throws instead of growing memory. */
    private fun readCapped(input: InputStream, cap: Long): ByteArray {
        val out = java.io.ByteArrayOutputStream()
        val buffer = ByteArray(CHUNK_BYTES)
        var total = 0L
        while (true) {
            val read = input.read(buffer)
            if (read < 0) break
            total += read
            if (total > cap) throw HlsFileLimitException("Response over the ${formatBytes(cap)} cap.")
            out.write(buffer, 0, read)
        }
        return out.toByteArray()
    }

    /**
     * Rename an HLS-file destination to its real container (`.mp4` → `.ts`): the
     * MediaStore row's display name + MIME type, or the plain file on older devices.
     * Returns the renamed URI, or null when the rename did not land (the caller keeps
     * the old name then — the file is still playable, only misnamed).
     */
    private fun renameHlsFileOutput(target: OutputTarget, newName: String, newMime: String): Uri? {
        if (target.isMediaStore) {
            val values = ContentValues().apply {
                put(MediaStore.Video.Media.DISPLAY_NAME, newName)
                put(MediaStore.Video.Media.MIME_TYPE, newMime)
            }
            val updated = runCatching { contentResolver.update(target.uri, values, null, null) }.getOrDefault(-1)
            return if (updated > 0) target.uri else null
        }
        val oldFile = File(requireNotNull(target.uri.path))
        val newFile = File(oldFile.parentFile, newName)
        return if (oldFile.renameTo(newFile)) Uri.fromFile(newFile) else null
    }

    /**
     * FallbackToSingle with a journal that already holds bytes: the temp
     * file is the download's resume proof, and throwing it away re-downloads
     * from zero (the 2815 resume regression). Seed the single connection
     * from the journal's contiguous prefix instead — copy the proven prefix
     * into the public output, point the entry at it, and let downloadSingle
     * Range-resume from the prefix end (its resume gate passes because the
     * public file's real length is now exactly the prefix). A zero prefix
     * means nothing is provably on disk, so the single connection starts
     * from zero exactly as before.
     *
     * The seed is best-effort and never fails the download: a copy that
     * cannot be proven drops the half-written destination and the segment
     * state and starts from zero, and a pause mid-copy keeps the journal
     * and the temp file so the next resume seeds again.
     */
    private suspend fun seedSingleFromJournal(id: String, entry: DeviceDownloadEntity) {
        val journal = repo.loadSegmentJournal(id)?.takeIf { it.totalBytes == entry.bytesTotal }
        val tempFile = segmentTempFile(id)
        val prefix = journal?.contiguousPrefixBytes() ?: 0L
        if (prefix <= 0L || !tempFile.exists() || tempFile.length() < prefix) {
            clearSegmentState(id)
            return
        }
        var target: OutputTarget? = null
        var seeded = false
        try {
            target = prepareOutput(entry)
            openOutput(target.uri, false).use { out ->
                tempFile.inputStream().use { input ->
                    val buffer = ByteArray(CHUNK_BYTES)
                    var remaining = prefix
                    while (remaining > 0) {
                        coroutineContext.ensureActive()
                        val read = input.read(buffer, 0, minOf(buffer.size.toLong(), remaining).toInt())
                        if (read < 0) break
                        out.write(buffer, 0, read)
                        remaining -= read
                    }
                    if (remaining > 0) throw IOException(
                        "temp file ended at ${prefix - remaining} of $prefix bytes",
                    )
                }
                out.flush()
            }
            seeded = true
            repo.setOutputUri(id, target.uri.toString())
            repo.markProgress(id, prefix, entry.bytesTotal)
            repo.clearSegmentJournal(id)
            deleteSegmentTemp(id)
        } catch (failure: Throwable) {
            // The half-written destination is unproven — drop it so the
            // single path starts from a clean zero instead of a file that
            // is part prefix, part nothing. A copy that already landed is
            // never deleted: the entry already points at it.
            if (!seeded) {
                target?.let { t ->
                    runCatching {
                        if (t.isMediaStore) contentResolver.delete(t.uri, null, null)
                        else File(requireNotNull(t.uri.path)).delete()
                    }
                }
            }
            if (failure is CancellationException) throw failure
            clearSegmentState(id)
        }
    }

    /**
     * Smart downloader (8 Dec 2026): adopt the watched prefix for a fresh
     * download. Best-effort and never fails the download: a decision that
     * cannot be proven, a pin that cannot land, or a copy that cannot be
     * proven all fall through to the normal download from zero. The pin
     * stays on a failed copy so a retry still reuses the bytes.
     */
    private suspend fun adoptWatchedBytes(id: String, entry: DeviceDownloadEntity) {
        val decision = runCatching { adoption.decide(entry.handle, entry.printLabel) }.getOrNull()
            ?: return
        val reuse = decision as? ReuseDecision.Reuse ?: return
        runCatching { cacheCoordinator.pinForDownload(KeepIdentity.sourceKeyFor(entry.handle)) }
        seedCachePrefix(id, entry, reuse)
    }

    /**
     * Smart downloader: copy the verified cache prefix [0, prefix) into the
     * public destination and point the entry at it, so the single connection
     * Range-resumes from the prefix end. Mirrors [seedSingleFromJournal]:
     * the copy is best-effort — a copy that cannot be proven drops the
     * half-written destination and the download starts from zero — and a
     * pause mid-copy keeps the pin so the next run adopts again. Only the
     * contiguous prefix is ever copied, never the pre-allocated zero tail.
     */
    private suspend fun seedCachePrefix(id: String, entry: DeviceDownloadEntity, reuse: ReuseDecision.Reuse) {
        val prefix = reuse.prefixBytes
        if (prefix <= 0L || !reuse.cacheFile.exists() || reuse.cacheFile.length() < prefix) return
        var target: OutputTarget? = null
        var seeded = false
        try {
            target = prepareOutput(entry)
            openOutput(target.uri, false).use { out ->
                reuse.cacheFile.inputStream().use { input ->
                    copyPrefixBytes(input, out, prefix)
                }
                out.flush()
            }
            seeded = true
            repo.setOutputUri(id, target.uri.toString())
            repo.markReused(id, prefix)
            repo.markProgress(id, prefix, entry.bytesTotal)
        } catch (failure: Throwable) {
            // The half-written destination is unproven — drop it so the
            // single path starts from a clean zero instead of a file that
            // is part prefix, part nothing. A copy that already landed is
            // never deleted: the entry already points at it.
            if (!seeded) {
                target?.let { t ->
                    runCatching {
                        if (t.isMediaStore) contentResolver.delete(t.uri, null, null)
                        else File(requireNotNull(t.uri.path)).delete()
                    }
                }
            }
            if (failure is CancellationException) throw failure
            // Any other failure: the download proceeds from zero below; the
            // pin stays so a retry still reuses the bytes.
        }
    }

    /**
     * R3: segmented parallel download into a pre-allocated temp file, merged
     * into the MediaStore destination only when every segment is done. The
     * MediaStore entry is created at merge time, never upfront — a PARTIAL
     * download must not leave a pending row in Movies/RaddStream. Returns the
     * outcome so the caller knows whether to fall back to a single connection.
     */
    private suspend fun downloadSegmented(
        id: String,
        entry: DeviceDownloadEntity,
        segmentCount: Int,
    ): SegmentedOutcome {
        val total = entry.bytesTotal
        val tempFile = segmentTempFile(id)
        tempFile.parentFile?.mkdirs()
        var latestJournal = repo.loadSegmentJournal(id)?.takeIf { it.totalBytes == total }
            ?: SegmentJournal.fresh(total, planSegments(total, segmentCount)).also {
                repo.saveSegmentJournal(id, it)
            }
        var downloaded = latestJournal.bytesDownloaded()
        var lastPersist = 0L
        // Data Saver mode (Dec 2026): count only the bytes this run
        // actually fetches. lastRecorded starts at the journal's
        // already-downloaded bytes, so a resume never counts old bytes twice.
        var lastRecorded = latestJournal.bytesDownloaded()
        repo.markRunning(id, downloaded, total)
        notifyProgress(id, entry, downloaded, total)
        val engine = SegmentedDownloader(
            // G1: the per-URL headers registered for this download's URL
            // ride the probe and every segment request. The tracker is
            // passed by name: a trailing lambda here would bind to the
            // last constructor parameter (headers), not to the tracker.
            OkHttpSegmentFetcher(
                client,
                callTracker = { call, active -> trackCall(id, call, active) },
                headers = UrlHeaderRegistry.shared.resolve(entry.url),
            ),
        )
        val outcome = try {
            engine.download(entry.url, tempFile, latestJournal) { done, snapshot ->
                downloaded = done
                val delta = done - lastRecorded
                if (delta > 0L) {
                    dataUsageTracker.recordDownloaded(delta)
                    lastRecorded = done
                }
                latestJournal = snapshot
                val now = SystemClock.elapsedRealtime()
                if (now - lastPersist >= NOTIFY_INTERVAL_MS) {
                    lastPersist = now
                    repo.saveSegmentJournal(id, snapshot)
                    repo.markProgress(id, done, total)
                    notifyProgress(id, entry, done, total)
                }
            }
        } catch (cancelled: CancellationException) {
            // Pause keeps everything: the temp file and the journal are the
            // resume proof. The repo's byte count is display-only; the journal
            // is what the next run trusts.
            repo.saveSegmentJournal(id, latestJournal)
            repo.entity(id)?.let { repo.markPaused(id, downloaded) }
            throw cancelled
        }
        return when (outcome) {
            is SegmentedOutcome.Complete -> {
                repo.saveSegmentJournal(id, outcome.journal)
                mergeSegmented(id, entry, tempFile, total, outcome.contentType)
                dataUsageTracker.flush()
                serverSettingsRepository.clearDownloadDeferral(id)
                outcome
            }
            is SegmentedOutcome.Partial -> {
                repo.saveSegmentJournal(id, outcome.journal)
                val reason = "${outcome.missingSegments.size} of " +
                    "${outcome.journal.segments.size} parts did not finish."
                repo.markPartial(id, outcome.journal.bytesDownloaded(), total, reason)
                repo.entity(id)?.let { notifyPartial(it, outcome.journal.bytesDownloaded(), total) }
                outcome
            }
            is SegmentedOutcome.Failed -> {
                clearSegmentState(id)
                repo.markFailed(id, outcome.journal.bytesDownloaded(), total, outcome.reason, errorKind = outcome.kind)
                repo.entity(id)?.let { notifyFailed(it, outcome.journal.bytesDownloaded(), total) }
                outcome
            }
            SegmentedOutcome.FallbackToSingle -> {
                // The seed in download() reads the journal — save the
                // engine's latest snapshot so the prefix it computes is
                // current, not up to one persist interval stale.
                repo.saveSegmentJournal(id, latestJournal)
                outcome
            }
        }
    }

    /**
     * Merge a fully-segmented temp file into the public destination, through
     * the same completion gate as the single connection: a partial or
     * wrong-type file is NEVER marked READY. A merge interrupted by a pause
     * keeps the temp file and the (complete) journal, so a Resume re-merges
     * instead of re-downloading.
     */
    private suspend fun mergeSegmented(
        id: String,
        entry: DeviceDownloadEntity,
        tempFile: File,
        total: Long,
        contentType: String,
    ) {
        val defect = completionDefect(total, total, contentType, entry.fileName)
        if (defect != null) {
            clearSegmentState(id)
            repo.markFailed(id, total, total, defect, errorKind = DeviceDownloadErrorKind.INCOMPLETE_FILE)
            repo.entity(id)?.let { repo.deleteOutput(it) }
            repo.entity(id)?.let { notifyFailed(it, total, total) }
            return
        }
        val target = prepareOutput(entry)
        repo.setOutputUri(id, target.uri.toString())
        try {
            openOutput(target.uri, false).use { out ->
                tempFile.inputStream().use { input ->
                    val buffer = ByteArray(CHUNK_BYTES)
                    while (true) {
                        coroutineContext.ensureActive()
                        val read = input.read(buffer)
                        if (read < 0) break
                        out.write(buffer, 0, read)
                    }
                }
                out.flush()
            }
        } catch (cancelled: CancellationException) {
            repo.markPaused(id, total)
            throw cancelled
        } catch (failure: Throwable) {
            clearSegmentState(id)
            repo.markFailed(
                id, total, total,
                failure.message?.takeIf { it.isNotBlank() }
                    ?: "The download could not be saved.",
                errorKind = DeviceDownloadErrorKind.SAVE_FAILED,
            )
            repo.entity(id)?.let { notifyFailed(it, total, total) }
            return
        }
        // 3 Dec 2026 (inventory 1-18): the merged file must be the whole
        // file — a stale temp file can carry the right byte count on paper
        // while the copy lands short. A measurable mismatch is a failed
        // save, never READY; an unmeasurable length is trusted (see
        // savedLengthMismatch).
        val savedLength = outputLength(target)
        if (savedLengthMismatch(savedLength, total)) {
            clearSegmentState(id)
            repo.markFailed(
                id, total, total,
                "Saved file is $savedLength of $total bytes.",
                errorKind = DeviceDownloadErrorKind.SAVE_FAILED,
            )
            repo.entity(id)?.let { repo.deleteOutput(it) }
            repo.entity(id)?.let { notifyFailed(it, total, total) }
            return
        }
        // 3 Dec 2026 (inventory 1-18): the bytes must be a video container
        // — a stale/corrupt temp file can pass the byte-count gate and
        // still be unparseable by ExoPlayer on local Play. Never READY on
        // a mismatch; the output is deleted so a resume starts clean.
        if (!containerHeadLooksLikeVideo(readHeadBytes(target.uri))) {
            clearSegmentState(id)
            repo.markFailed(
                id, total, total,
                "Saved file is not a playable video.",
                errorKind = DeviceDownloadErrorKind.INCOMPLETE_FILE,
            )
            repo.entity(id)?.let { repo.deleteOutput(it) }
            repo.entity(id)?.let { notifyFailed(it, total, total) }
            return
        }
        if (!finalizeOutput(target.uri, entry.mimeType)) {
            clearSegmentState(id)
            repo.markFailed(
                id, total, total,
                "The download could not be saved.",
                errorKind = DeviceDownloadErrorKind.SAVE_FAILED,
            )
            repo.entity(id)?.let { repo.deleteOutput(it) }
            repo.entity(id)?.let { notifyFailed(it, total, total) }
            return
        }
        repo.markReady(id, total, total, target.uri.toString())
        tempFile.delete()
        repo.clearSegmentJournal(id)
        notifyCompleted(entry.title)
    }

    /** The app-private temp file one segmented download assembles into. */
    private fun segmentTempFile(id: String): File =
        File(File(cacheDir, SEGMENT_DIR), "$id.tmp")

    /** Drop a segmented download's temp file and journal (finished, failed hard, or removed). */
    private fun clearSegmentState(id: String) {
        deleteSegmentTemp(id)
        repo.clearSegmentJournal(id)
    }

    private fun deleteSegmentTemp(id: String) {
        runCatching { segmentTempFile(id).delete() }
    }

    private suspend fun downloadSingle(
        id: String,
        entry: DeviceDownloadEntity,
        // 9 Dec 2026 (re-mint, G2): true once this invocation already spent
        // its one mid-transfer re-mint — a re-minted fetch that fails again
        // fails honestly instead of re-resolving in a loop.
        reMintTried: Boolean = false,
    ): Unit = withContext(Dispatchers.IO) {
        var downloaded = entry.bytesDownloaded.coerceAtLeast(0L)
        var total = entry.bytesTotal
        var target: OutputTarget? = null
        var output: OutputStream? = null
        var contentType = ""
        // 3 Dec 2026: the in-flight call, kept so the failure catch can
        // tell a pause (the call was cancelled) from a failure.
        var fetchCall: Call? = null
        try {
            target = prepareOutput(entry)
            repo.setOutputUri(id, target.uri.toString())

            // A resume is only safe when the stored offset is the destination's EXACT length.
            // A kill mid-write can leave the file ahead of the last persisted figure (append
            // would then duplicate the difference inside the video) or behind it (a gap). The
            // same rule as a provider's append refusal: the only correct restart is a fresh
            // request from zero. An unmeasurable length is trusted and proceeds — unless the
            // offset is already at the total (3 Dec 2026, inventory 1-17): then there is no
            // remainder left to fetch, and sending an empty Range ("bytes=<total>-") earns a
            // 416, so the only correct restart is from zero.
            if (downloaded > 0 && resumeNeedsRestart(downloaded, total, outputLength(target))) {
                repo.resetResume(id)
                downloaded = 0L
            }

            val builder = Request.Builder()
                .url(entry.url)
                .header("User-Agent", Brand.userAgent)
                // G1 (9 Dec 2026): the per-URL headers the server served
                // for this link, registered at enqueue time against this
                // exact URL — sent with the file request (OkHttp carries
                // them across the redirector's 302). After the brand UA,
                // so a per-item User-Agent wins for this request only; the
                // resume Range below is set after, owned by the downloader.
                .applyPerItemHeaders(UrlHeaderRegistry.shared.resolve(entry.url), entry.url)
            if (downloaded > 0) builder.header("Range", "bytes=$downloaded-")
            // 3 Dec 2026: the call is tracked for the whole fetch — the
            // pause handler cancels it, so a blocked read aborts at once
            // instead of draining buffered data after the tap. 7 Dec 2026
            // (flaky failed-load retry): the first request retries a
            // transient failure (see executeFirstFetchWithRetry) — one
            // dropped connection used to fail the whole download at
            // 0 bytes. The winning call stays tracked through the body,
            // exactly as before; a failed attempt is untracked first.
            val (call, firstResponse) = executeFirstFetchWithRetry(
                newCall = {
                    client.newCall(builder.build()).also {
                        fetchCall = it
                        trackCall(id, it, true)
                    }
                },
                onFailedAttempt = { failed -> trackCall(id, failed, false) },
            )
            try {
                // The helper only returns a successful response, so the
                // old isSuccessful guard here is gone, not moved.
                firstResponse.use { answer ->
                    // G1: harvest any session cookie the file host set, so
                    // a later request to the same host (a segment fetch, a
                    // resume) can present it.
                    CookieSessionStore.shared.harvestFrom(entry.url, answer)
                    val body = answer.body ?: throw IOException("empty body")
                    contentType = answer.header("Content-Type").orEmpty()
                    if (downloaded > 0 && answer.code != 206) {
                        // 7 Dec 2026 (build 2817): the server ignored the
                        // Range header, so this resume restarts from zero.
                        // Zero the stored progress at once — the row must
                        // never keep showing the bytes it is about to lose.
                        downloaded = 0L
                        repo.resetResume(id)
                    }
                    val transportTotal = totalBytes(answer.header("Content-Range"), body.contentLength(), downloaded)
                    if (transportTotalMismatch(entry.bytesTotal, transportTotal)) {
                        // The file the server is sending is not the one the descriptor
                        // described — never download a different file under the pressed
                        // entry's name. The segmented path makes the same call at its
                        // probe ("The file changed on the server..."). Fail as
                        // link_expired so the retry re-resolves and restarts from zero.
                        repo.markFailed(id, downloaded, entry.bytesTotal, "The file changed on the server; the saved parts no longer match it.", errorKind = DeviceDownloadErrorKind.LINK_EXPIRED)
                        repo.entity(id)?.let { repo.deleteOutput(it) }
                        repo.resetResume(id)
                        repo.entity(id)?.let { notifyFailed(it, downloaded, entry.bytesTotal) }
                        return@withContext
                    }
                    // 3 Dec 2026 (inventory 1-2): the descriptor's total wins — a
                    // fetched file's Content-Range must never override it (the 3 Dec
                    // re-test: a 25.59 GB BluRay's Content-Range produced a 27.5 GB
                    // total for a ~997 MB file). The transport total is only the
                    // fallback when the resolve named no size.
                    total = effectiveDownloadTotal(entry.bytesTotal, transportTotal)
                    // Some providers refuse append mode. A Range response starts at the old
                    // offset, so the only correct restart is a fresh request from zero.
                    val stream = try {
                        openOutput(target.uri, downloaded > 0)
                    } catch (refusal: IOException) {
                        if (downloaded == 0L) throw refusal
                        repo.resetResume(id)
                        val fresh = repo.entity(id) ?: return@withContext
                        downloadSingle(id, fresh)
                        return@withContext
                    }
                    output = stream
                    repo.markRunning(id, downloaded, total)
                    notifyProgress(id, entry, downloaded, total)

                    body.byteStream().use { input ->
                        val buffer = ByteArray(CHUNK_BYTES)
                        var lastNotify = 0L
                        while (true) {
                            coroutineContext.ensureActive()
                            val read = input.read(buffer)
                            if (read < 0) break
                            stream.write(buffer, 0, read)
                            downloaded += read
                            // Data Saver mode (Dec 2026): count only newly
                            // fetched bytes. On a resume `downloaded`
                            // starts at the already-saved offset and `read`
                            // is only the new bytes, so a resume never
                            // counts old bytes twice.
                            dataUsageTracker.recordDownloaded(read.toLong())
                            val now = SystemClock.elapsedRealtime()
                            if (now - lastNotify >= NOTIFY_INTERVAL_MS) {
                                lastNotify = now
                                repo.markProgress(id, downloaded, total)
                                notifyProgress(id, entry, downloaded, total)
                            }
                        }
                    }
                }
            } finally {
                trackCall(id, call, false)
            }
            output?.flush()
            output?.close()
            output = null
            // Audit critical 9: never mark a partial or empty file READY — the post-write gate
            // (see singlePathGateFailure) judges what actually arrived, in order: byte-count /
            // content-type, then the container sniff, then the saved length the segmented merge
            // already checked (1-18 / 1-20). Any failure deletes the output so a resume starts
            // clean. 9 Dec 2026 (unknown-size completion, G6): reaching here means the read
            // loop ended on a clean EOF — a dropped connection or truncated body throws into
            // the catch below instead — so a total-less transfer proves completeness here
            // (clean end + playable type + video container + saved length == bytes written)
            // and may land READY with its final size set to the actual bytes.
            val gateFailure = singlePathGateFailure(
                downloaded, total, contentType, entry.fileName,
                readHeadBytes(target.uri), outputLength(target),
                streamEndedCleanly = true,
            )
            if (gateFailure != null) {
                repo.markFailed(id, downloaded, total, gateFailure.message, errorKind = gateFailure.kind)
                repo.entity(id)?.let { repo.deleteOutput(it) }
                repo.resetResume(id)
                repo.entity(id)?.let { notifyFailed(it, downloaded, total) }
                return@withContext
            }
            if (!finalizeOutput(target.uri, entry.mimeType)) {
                repo.markFailed(
                    id, downloaded, total,
                    "The download could not be saved.",
                    errorKind = DeviceDownloadErrorKind.SAVE_FAILED,
                )
                repo.entity(id)?.let { repo.deleteOutput(it) }
                repo.resetResume(id)
                repo.entity(id)?.let { notifyFailed(it, downloaded, total) }
                return@withContext
            }
            repo.markReady(id, downloaded, total, target.uri.toString())
            // Smart downloader: the watched bytes now live in the public
            // download, so the private cache copy must not duplicate the
            // storage. Failure/cancel keeps the pin (and the task) so a
            // retry still reuses the bytes.
            if (entry.reusedBytes > 0) {
                runCatching {
                    cacheCoordinator.cancelTaskForSourceKey(KeepIdentity.sourceKeyFor(entry.handle))
                }
            }
            dataUsageTracker.flush()
            serverSettingsRepository.clearDownloadDeferral(id)
            notifyCompleted(entry.title)
        } catch (cancelled: CancellationException) {
            closeQuietly(output)
            // The coroutine owns the exact byte count it wrote, so its pause offset is the only
            // authoritative one. The service's pause handler already stamped PAUSED with a value
            // from the throttled snapshot (up to NOTIFY_INTERVAL_MS + one chunk behind this
            // local); overwriting it here is what keeps a resumed Range request aligned with the
            // file's real end. A resumed download opens in append mode, so an offset SHORTER
            // than the file duplicates the gap between the two inside the video — which is why
            // this write must not be skipped just because the state already reads PAUSED.
            // A deleted row (cancel) is gone from the store, so it is not resurrected here.
            if (repo.entity(id) != null) {
                repo.markPaused(id, downloaded)
            }
            throw cancelled
        } catch (failure: Throwable) {
            closeQuietly(output)
            val now = repo.entity(id)
            // 3 Dec 2026: a call cancelled on pause throws a bare
            // "Canceled" IOException out of the blocked read. The call
            // itself says it was cancelled, so this is a pause, not a
            // failure — no dependence on whether the job's cancellation
            // has landed yet. The row keeps the pause the viewer asked
            // for (and the exact byte count, for a clean Range resume).
            if (now != null && fetchCall?.isCanceled() == true) {
                repo.markPaused(id, downloaded)
                return@withContext
            }
            if (now != null && now.state != DeviceDownloadState.PAUSED) {
                // 9 Dec 2026 (re-mint, G2): the transfer outlived its signed
                // URL — re-resolve the SAME handle once and continue from
                // the stored byte offset instead of failing and restarting
                // from zero. The re-mint only swaps the URL under the
                // bytes already on disk (same file, proven by byte count);
                // the recursive call then Range-resumes from the offset,
                // and a re-resolved URL that still answers non-206 to the
                // Range restarts from zero there, as the last resort.
                // One re-mint per invocation: a second expiry failure falls
                // through to the honest failure below.
                if (!reMintTried && downloaded > 0 && isReMintableFailure(failure) &&
                    repo.reMintSameHandle(id)
                ) {
                    val fresh = repo.entity(id)
                    if (fresh != null) {
                        downloadSingle(id, fresh, reMintTried = true)
                        return@withContext
                    }
                }
                // The real exception, not the default sentence: a disk-full
                // failure and a network failure must not store the same words.
                // The message stays the stored diagnostic; the row paints the
                // mapped sentence for the kind, never this string.
                val reason = failure.message?.takeIf { it.isNotBlank() }
                    ?: "Download stopped before it finished."
                repo.markFailed(
                    id, downloaded, total, reason,
                    errorKind = downloadFailureKind(failure),
                )
                notifyFailed(now, downloaded, total, reason)
            }
        }
    }

    private data class OutputTarget(val uri: Uri, val isMediaStore: Boolean)

    private fun prepareOutput(entry: DeviceDownloadEntity): OutputTarget {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val existing = entry.localUri
                ?.let { runCatching { Uri.parse(it) }.getOrNull() }
                ?.takeIf { it.scheme == "content" }
            if (existing != null) return OutputTarget(existing, true)
            val values = ContentValues().apply {
                put(MediaStore.Video.Media.DISPLAY_NAME, entry.fileName)
                put(MediaStore.Video.Media.MIME_TYPE, entry.mimeType)
                put(
                    MediaStore.Video.Media.RELATIVE_PATH,
                    "${Environment.DIRECTORY_MOVIES}/$SUBDIR",
                )
                put(MediaStore.Video.Media.IS_PENDING, 1)
            }
            val uri = contentResolver.insert(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, values)
                ?: throw IOException("MediaStore refused the destination")
            return OutputTarget(uri, true)
        }
        val file = publicFile(entry.fileName)
        file.parentFile?.mkdirs()
        if (!file.exists()) file.createNewFile()
        return OutputTarget(Uri.fromFile(file), false)
    }

    /** The destination's current byte length, or -1 when the provider will not say. */
    private fun outputLength(target: OutputTarget): Long = when {
        !target.isMediaStore -> runCatching { File(requireNotNull(target.uri.path)).length() }.getOrDefault(-1L)
        else -> runCatching {
            contentResolver.openAssetFileDescriptor(target.uri, "r")?.use { afd ->
                if (afd.length >= 0) afd.length else -1L
            } ?: -1L
        }.getOrDefault(-1L)
    }

    private fun openOutput(uri: Uri, append: Boolean): OutputStream {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && uri.scheme == "content") {
            val mode = if (append) "wa" else "w"
            return contentResolver.openOutputStream(uri, mode)
                ?: throw IOException("could not open the download destination")
        }
        val file = File(requireNotNull(uri.path))
        return FileOutputStream(file, append)
    }

    /**
     * Clear IS_PENDING (or scan the file) so the download is visible in the
     * Local library. Returns true when the entry was made visible. 3 Dec
     * 2026 (inventory 1-18): this used to swallow the update in runCatching
     * and return Unit, so a silent finalize failure left the row pending
     * and invisible while the download was marked READY; a failed update
     * (no row matched, or the update threw) is now a failed save. The
     * pre-Q scan path has no success signal, so it stays best-effort and
     * returns true.
     */
    private fun finalizeOutput(uri: Uri, mime: String): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && uri.scheme == "content") {
            val values = ContentValues().apply {
                put(MediaStore.Video.Media.IS_PENDING, 0)
            }
            val updated = runCatching { contentResolver.update(uri, values, null, null) }.getOrDefault(-1)
            return updated > 0
        } else {
            uri.path?.let { path ->
                runCatching {
                    MediaScannerConnection.scanFile(this, arrayOf(path), arrayOf(mime), null)
                }
            }
            return true
        }
    }

    /**
     * The first bytes of a saved destination, for the container sniff
     * ([containerHeadLooksLikeVideo]) — empty when the file is unreadable,
     * which the sniff treats as "not a video container". A few KB only,
     * never the whole file.
     */
    private fun readHeadBytes(uri: Uri, maxBytes: Int = CONTAINER_HEAD_BYTES): ByteArray =
        runCatching {
            contentResolver.openInputStream(uri)?.use { input ->
                val head = ByteArray(maxBytes)
                var read = 0
                while (read < maxBytes) {
                    val n = input.read(head, read, maxBytes - read)
                    if (n < 0) break
                    read += n
                }
                head.copyOf(read)
            } ?: ByteArray(0)
        }.getOrDefault(ByteArray(0))

    private fun publicFile(fileName: String): File = File(
        File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_MOVIES), SUBDIR),
        fileName,
    )

    private fun totalBytes(contentRange: String?, contentLength: Long, already: Long): Long {
        contentRange?.substringAfterLast('/')?.trim()?.toLongOrNull()?.takeIf { it > 0 }
            ?.let { return it }
        if (contentLength > 0) return already + contentLength
        return 0L
    }

    private fun closeQuietly(output: OutputStream?) {
        runCatching { output?.close() }
    }

    // ── notification ────────────────────────────────────────────────────────────

    private fun ensureForeground(id: String) {
        val entry = repo.entity(id) ?: return
        if (foreground) return
        ServiceCompat.startForeground(
            this,
            NOTIFICATION_ID,
            buildNotification(entry, entry.state, entry.bytesDownloaded, entry.bytesTotal),
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
            } else {
                0
            },
        )
        foreground = true
    }

    private fun notifyProgress(
        id: String,
        entry: DeviceDownloadEntity,
        downloaded: Long,
        total: Long,
    ) {
        val current = repo.entity(id) ?: entry
        if (!foreground || current.state == DeviceDownloadState.PAUSED) return
        notifications.notify(
            NOTIFICATION_ID,
            buildNotification(current, DeviceDownloadState.DOWNLOADING, downloaded, total),
        )
    }

    private fun notifyPaused(entry: DeviceDownloadEntity) {
        if (foreground) {
            ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_DETACH)
            foreground = false
        }
        notifications.notify(
            NOTIFICATION_ID,
            buildNotification(entry, DeviceDownloadState.PAUSED, entry.bytesDownloaded, entry.bytesTotal),
        )
    }

    private fun notifyPartial(entry: DeviceDownloadEntity, downloaded: Long, total: Long) {
        notifications.notify(
            NOTIFICATION_ID,
            buildNotification(entry, DeviceDownloadState.PARTIAL, downloaded, total),
        )
    }

    private fun notifyFailed(
        entry: DeviceDownloadEntity,
        downloaded: Long,
        total: Long,
        reason: String? = null,
    ) {
        // APP-13: the failed download joins the diagnostics timeline with
        // its title, print label (quality language), bytes, and the failure
        // reason — never the raw exception, never the URL. The reason is
        // passed explicitly because one call site notifies with the
        // pre-failure entity snapshot, whose stored error is stale.
        DiagnosticsBus.recordDownload(
            severity = DiagnosticsSeverity.ERROR,
            summary = "Download failed: ${entry.title}",
            title = entry.title,
            quality = entry.printLabel.takeIf { it.isNotBlank() },
            detail = "$downloaded of $total bytes",
            error = reason ?: entry.error,
        )
        notifications.notify(
            NOTIFICATION_ID,
            buildNotification(entry, DeviceDownloadState.FAILED, downloaded, total),
        )
    }

    private fun notifyCompleted(title: String) {
        // APP-13: the completed download joins the timeline (INFO — the
        // Problems tab never shows it, the Timeline does).
        DiagnosticsBus.recordDownload(
            severity = DiagnosticsSeverity.INFO,
            summary = "Download complete: $title",
            title = title,
        )
        notifications.notify(COMPLETE_NOTIFICATION_ID, completedNotification(title))
    }

    private fun buildNotification(
        entry: DeviceDownloadEntity,
        state: DeviceDownloadState,
        downloaded: Long,
        total: Long,
    ): Notification {
        val percent = if (total > 0) ((downloaded * 100) / total).toInt().coerceIn(0, 100) else 0
        val text = when (state) {
            DeviceDownloadState.QUEUED -> "Queued"
            // Phase 4 (Downloads #6): the same percent + bytes + speed +
            // ETA as the row — never percent alone.
            DeviceDownloadState.DOWNLOADING -> {
                val (rate, eta) = repo.liveRate(entry.id) ?: (0L to null)
                downloadNotificationText(downloaded, total, rate, eta)
            }
            DeviceDownloadState.PAUSED -> "Paused — ${formatBytes(downloaded)} saved"
            DeviceDownloadState.READY -> "Saved to Movies/$SUBDIR"
            DeviceDownloadState.FAILED -> "Stopped — open Downloads to resume"
            DeviceDownloadState.PARTIAL -> "Partially saved — retry to finish the missing parts"
        }
        val builder = NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentTitle(entry.title)
            .setContentText(text)
            .setOnlyAlertOnce(true)
            // D6: a download's notification is public on the lock screen —
            // progress + Pause/Cancel actions, not a hidden "content
            // hidden" stub. (No MediaSession chip: the notification carries
            // no media session, so there is nothing more to surface.)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setContentIntent(openAppIntent())
            .setOngoing(state == DeviceDownloadState.DOWNLOADING ||
                state == DeviceDownloadState.QUEUED)
        if (state == DeviceDownloadState.DOWNLOADING && total > 0) {
            builder.setProgress(100, percent, false)
        } else if (state == DeviceDownloadState.DOWNLOADING) {
            builder.setProgress(0, 0, true)
        }
        when (state) {
            DeviceDownloadState.DOWNLOADING, DeviceDownloadState.QUEUED ->
                builder.addAction(0, "Pause", serviceIntent(ACTION_PAUSE, entry.id))
            DeviceDownloadState.PAUSED, DeviceDownloadState.FAILED, DeviceDownloadState.PARTIAL ->
                builder.addAction(0, "Resume", resumeIntent(entry.id))
            else -> Unit
        }
        builder.addAction(0, "Cancel", serviceIntent(ACTION_CANCEL, entry.id))
        return builder.build()
    }

    private fun completedNotification(title: String): Notification =
        NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle(title)
            .setContentText("Download complete · Movies/$SUBDIR")
            .setAutoCancel(true)
            // D6: the completion notice is public on the lock screen too.
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setContentIntent(openAppIntent())
            .build()

    private fun serviceIntent(action: String, id: String): PendingIntent =
        PendingIntent.getService(
            this,
            (action + id).hashCode(),
            Intent(this, DownloadService::class.java).setAction(action).putExtra(EXTRA_ID, id),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

    private fun resumeIntent(id: String): PendingIntent =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            PendingIntent.getForegroundService(
                this,
                (ACTION_START + id).hashCode(),
                Intent(this, DownloadService::class.java)
                    .setAction(ACTION_START)
                    .putExtra(EXTRA_ID, id),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        } else {
            serviceIntent(ACTION_START, id)
        }

    private fun openAppIntent(): PendingIntent {
        val launch = packageManager.getLaunchIntentForPackage(packageName)
            ?: Intent(this, MainActivity::class.java)
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        return PendingIntent.getActivity(
            this,
            0,
            launch,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun finishIfIdle() {
        if (activeId != null) return
        val pending = nextStartableQueued()
        if (pending != null) {
            queue.addLast(pending.id)
            pump()
            return
        }
        if (foreground) {
            ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
            foreground = false
        }
        stopSelf()
    }

    companion object {
        private const val CHANNEL_ID = "radd_downloads"

        /** "450 MB", "1.0 GB" — the decimal units the rows use. */
        internal fun formatBytes(bytes: Long): String = when {
            bytes >= 1_000_000_000 -> "%.1f GB".format(bytes / 1_000_000_000.0)
            bytes >= 1_000_000 -> "%.0f MB".format(bytes / 1_000_000.0)
            bytes >= 1_000 -> "%.0f KB".format(bytes / 1_000.0)
            else -> "$bytes B"
        }

        /**
         * DL-1 (7 Dec 2026): whether a failure is a full disk (ENOSPC) —
         * the write threw "No space left on device", or an ErrnoException
         * carrying errno 28 is somewhere in the cause chain (MediaStore
         * wraps the errno this way). A disk-full write and a network drop
         * must never store the same kind: the first is a save failure, the
         * second a transfer failure, and the row paints a different
         * sentence for each. Pure, so a unit test pins it.
         */
        internal fun isNoSpaceLeftOnDevice(failure: Throwable): Boolean {
            var current: Throwable? = failure
            while (current != null) {
                val errno = current as? android.system.ErrnoException
                if (errno != null && errno.errno == android.system.OsConstants.ENOSPC) return true
                if (current.message?.contains("no space left on device", ignoreCase = true) == true) return true
                current = current.cause
            }
            return false
        }

        /**
         * Phase 4 (Downloads #5): a download failure → its stable kind.
         * A 404/410 means the banked link is dead (retry must re-resolve);
         * 403 is a refusal, not a retry; 429 is honoured, never hammered;
         * anything else is a dropped transfer. DL-1 (7 Dec 2026): a full
         * disk is checked FIRST — a mid-write ENOSPC is a failed save
         * ("Could not save the file on this device. Check storage and
         * retry."), never a transfer failure, whatever else the exception
         * carries. Pure, so a unit test pins it.
         */
        internal fun downloadFailureKind(failure: Throwable): String = when {
            isNoSpaceLeftOnDevice(failure) -> DeviceDownloadErrorKind.SAVE_FAILED
            failure is DownloadHttpException -> when (failure.code) {
                404, 410 -> DeviceDownloadErrorKind.LINK_EXPIRED
                403 -> DeviceDownloadErrorKind.HOST_REFUSED
                429 -> DeviceDownloadErrorKind.RATE_LIMITED
                else -> DeviceDownloadErrorKind.TRANSFER_FAILED
            }
            else -> DeviceDownloadErrorKind.TRANSFER_FAILED
        }

        /**
         * 9 Dec 2026 (re-mint, G2): may this failure be an expired mint
         * worth one re-resolve of the same handle? A 403/404/410 from the
         * first fetch is the signed URL dying (a host answers an expired
         * presigned URL with 403; the redirector answers a dead handle
         * with 404/410), and a mid-body [IOException] is the open
         * connection dying under a transfer that outlived its mint. A 429
         * is NOT re-mintable — the bucket is full, re-pressing is the
         * hammering the rate limit exists to stop — and neither is a
         * 5xx the first fetch already retried three times, nor a
         * non-IO failure (save errors, bugs). Pure, so a unit test pins it.
         */
        internal fun isReMintableFailure(failure: Throwable): Boolean = when (failure) {
            is DownloadHttpException -> failure.code == 403 || failure.code == 404 || failure.code == 410
            // A full disk is an IOException too, but no re-resolve can fix
            // it — the save would fail again on the same bytes.
            is IOException -> !isNoSpaceLeftOnDevice(failure)
            else -> false
        }

        /**
         * Phase 4 (Downloads #6): the foreground notification carries the
         * same percent + bytes + speed + ETA as the row — "Downloading 45% ·
         * 450 MB / 1.0 GB · 12.0 MB/s · about 1 min left" — never percent
         * alone. Pure, so a unit test pins it without a service.
         */
        internal fun downloadNotificationText(
            downloaded: Long,
            total: Long,
            bytesPerSec: Long,
            etaSeconds: Long?,
        ): String {
            if (downloaded <= 0L && total <= 0L) return "Downloading — starting…"
            val percent = if (total > 0) {
                "${((downloaded * 100) / total).toInt().coerceIn(0, 100)}% · "
            } else {
                ""
            }
            val bytes = if (total > 0) {
                "${formatBytes(downloaded)} / ${formatBytes(total)}"
            } else {
                formatBytes(downloaded)
            }
            val speed = if (bytesPerSec > 0) {
                DownloadSpeed.formatSpeed(bytesPerSec) +
                    (DownloadSpeed.formatEta(etaSeconds)?.let { " · $it" } ?: "")
            } else {
                "calculating…"
            }
            return "Downloading $percent$bytes · $speed"
        }

        /**
         * Smart downloader (8 Dec 2026): copy exactly [prefixBytes] from
         * [input] to [out] — the verified prefix [0, prefix), never more.
         * Cancellable: a pause mid-copy aborts at the next chunk. Pure
         * I/O, so a unit test pins it with byte-array streams (see
         * SmartDownloadCopyTest). An input that ends early throws: a
         * short copy must never pose as a proven prefix.
         */
        internal suspend fun copyPrefixBytes(input: InputStream, out: OutputStream, prefixBytes: Long) {
            val buffer = ByteArray(CHUNK_BYTES)
            var remaining = prefixBytes
            while (remaining > 0) {
                coroutineContext.ensureActive()
                val read = input.read(buffer, 0, minOf(buffer.size.toLong(), remaining).toInt())
                if (read < 0) {
                    throw IOException("cache file ended at ${prefixBytes - remaining} of $prefixBytes bytes")
                }
                out.write(buffer, 0, read)
                remaining -= read
            }
        }

        private const val NOTIFICATION_ID = 7101
        private const val COMPLETE_NOTIFICATION_ID = 7102
        private const val EXTRA_ID = "download_id"
        private const val ACTION_START = "com.raddstream.app.downloads.START"
        /** Data Saver mode (Dec 2026): tap-to-override — start a deferred download now. */
        private const val ACTION_START_NOW = "com.raddstream.app.downloads.START_NOW"
        private const val ACTION_PAUSE = "com.raddstream.app.downloads.PAUSE"
        private const val ACTION_CANCEL = "com.raddstream.app.downloads.CANCEL"
        private const val SUBDIR = "RaddStream"
        private const val SEGMENT_DIR = "segmented"
        private const val CHUNK_BYTES = 64 * 1024

        /**
         * How many head bytes the container sniff reads — 12 covers every
         * magic below (EBML 4, ftyp at offset 4, RIFF + "AVI " at offset 8);
         * 16 leaves room for a longer magic later.
         */
        private const val CONTAINER_HEAD_BYTES = 16
        // D8: the progress tick is 250 ms, not 750 — the row and the
        // notification track a moving download instead of jumping in
        // three-quarter-second steps.
        private const val NOTIFY_INTERVAL_MS = 250L

        /** Video filename extensions a generic-binary download may carry. */
        private val VIDEO_FILE_EXTENSIONS = setOf("mkv", "mp4", "webm", "avi", "mov")

        /**
         * 3 Dec 2026 (inventory 1-17): a completed download is playable media when the
         * transport reports a video MIME type, or when it says the generic binary type
         * (application/octet-stream — what real file hosts serve for .mkv) AND the
         * filename names a video file. The filename check is what keeps a .zip served
         * as octet-stream out (inventory 1-16): a .zip is never a playable download.
         * Parameters on the Content-Type ("; charset=…") are ignored; an empty type
         * proves nothing and is refused. Pure, so a unit test pins it.
         */
        internal fun isPlayableContentType(contentType: String, fileName: String): Boolean {
            if (contentType.startsWith("video/", ignoreCase = true)) return true
            val base = contentType.substringBefore(';').trim()
            if (!base.equals("application/octet-stream", ignoreCase = true)) return false
            val ext = fileName.substringAfterLast('.', "").lowercase()
            return ext in VIDEO_FILE_EXTENSIONS
        }

        /**
         * 3 Dec 2026 (inventory 1-17): whether a resume must restart from zero
         * instead of sending a Range. A stored offset that is not the
         * destination's exact length is a mismatch (append would duplicate or
         * gap the bytes); an offset already at or past the total has no
         * remainder left to fetch, so sending "bytes=<total>-" earns a 416 —
         * restart from zero whether the destination verifies or not. An
         * unmeasurable length (-1) is still trusted for a partial download.
         * Pure, so a unit test pins it.
         */
        internal fun resumeNeedsRestart(downloaded: Long, total: Long, onDisk: Long): Boolean =
            when {
                downloaded <= 0L -> false
                downloaded >= total && total > 0 -> true
                onDisk >= 0 && onDisk != downloaded -> true
                else -> false
            }

        /**
         * Lane 3 (7 Dec 2026): whether a resume may try the resumable
         * switch. Only the resume the segmented fallback never sees: no
         * fallback ran (a resume with bytes and no journal runs no
         * segmented attempt, so `fellBack` stays false), bytes are
         * already on disk, and runner-ups exist to switch to. A fresh
         * download (zero bytes) has nothing to rescue, and a row with no
         * backups has nowhere to go. Pure, so a unit test pins it.
         */
        internal fun shouldAttemptResumeSwitch(
            fellBack: Boolean,
            bytesDownloaded: Long,
            backupHandles: List<String>,
        ): Boolean =
            !fellBack && bytesDownloaded > 0L && backupHandles.isNotEmpty()

        /**
         * Null when the transfer provably completed as video; otherwise the failure reason.
         *
         * 9 Dec 2026 (unknown-size completion, G6): a host that never
         * reports a size can still prove a complete download — when the
         * transfer's read loop reached a clean end of stream. The loop
         * only exits on EOF (`read < 0`); a dropped connection or a
         * truncated body throws into the catch instead, so reaching
         * this gate after the loop IS the completeness proof, together
         * with the playable content type and the container sniff the
         * gate already runs. [streamEndedCleanly] is false for every
         * caller that cannot prove a clean EOF (the segmented merge
         * always knows its total), so the old refusal is unchanged
         * there. Pure, so a unit test pins it.
         */
        internal fun completionDefect(
            downloaded: Long,
            total: Long,
            contentType: String,
            fileName: String = "",
            streamEndedCleanly: Boolean = false,
        ): String? =
            when {
                downloaded <= 0L -> "Downloaded nothing."
                total <= 0L && !streamEndedCleanly -> "Server did not report a size, so completeness cannot be verified."
                downloaded < total -> "Incomplete: $downloaded of $total bytes."
                !isPlayableContentType(contentType, fileName) ->
                    "Unexpected content type: ${contentType.ifBlank { "none" }}."
                else -> null
            }

        /**
         * 3 Dec 2026 (inventory 1-18): whether the first bytes of a saved
         * file are a video container. The completion gate used to trust byte
         * counts and the Content-Type header only, so a stale/corrupt temp
         * file resumed from a persisted journal was marked READY and
         * ExoPlayer failed to parse it on local Play ("Playback failed.
         * Retry, or try another version."). The check accepts ANY known
         * video container and is never keyed off the filename extension:
         * the filename is mime-derived (an octet-stream .mkv is saved as
         * ".mp4" — see the 1-17 note in [isPlayableContentType]), so an
         * extension-keyed check would reject the very file 1-17 fixed.
         * Pure, so a unit test pins it.
         */
        internal fun containerHeadLooksLikeVideo(head: ByteArray): Boolean {
            // EBML: Matroska (.mkv) and WebM — the 1A 45 DF A3 magic.
            if (head.size >= 4 &&
                head[0] == 0x1A.toByte() && head[1] == 0x45.toByte() &&
                head[2] == 0xDF.toByte() && head[3] == 0xA3.toByte()
            ) return true
            // ISO base media file format: .mp4 / .mov — "ftyp" (or the
            // "wide" box some .mov files start with) at offset 4, after a
            // 4-byte box size.
            if (head.size >= 8 &&
                head[4] == 'f'.code.toByte() && head[5] == 't'.code.toByte() &&
                head[6] == 'y'.code.toByte() && head[7] == 'p'.code.toByte()
            ) return true
            if (head.size >= 8 &&
                head[4] == 'w'.code.toByte() && head[5] == 'i'.code.toByte() &&
                head[6] == 'd'.code.toByte() && head[7] == 'e'.code.toByte()
            ) return true
            // AVI: "RIFF" + 4-byte size + "AVI ".
            if (head.size >= 12 &&
                head[0] == 'R'.code.toByte() && head[1] == 'I'.code.toByte() &&
                head[2] == 'F'.code.toByte() && head[3] == 'F'.code.toByte() &&
                head[8] == 'A'.code.toByte() && head[9] == 'V'.code.toByte() &&
                head[10] == 'I'.code.toByte() && head[11] == ' '.code.toByte()
            ) return true
            return false
        }

        /**
         * HLS-to-file (9 Dec 2026): whether the first bytes of a saved file are an MPEG-TS
         * stream — the 0x47 sync byte at the start of every 188-byte packet. A head too
         * short to prove the second packet trusts the first sync byte alone. Pure, so a
         * unit test pins it.
         */
        internal fun containerHeadLooksLikeTs(head: ByteArray): Boolean {
            if (head.isEmpty() || head[0] != 0x47.toByte()) return false
            if (head.size < 189) return true
            return head[188] == 0x47.toByte()
        }

        /**
         * 3 Dec 2026 (inventory 1-18): whether a saved file's measured
         * length disagrees with the expected total. An unmeasurable length
         * (-1) is trusted — the same rule the resume path already uses —
         * so only a known mismatch fails the save. Pure, so a unit test
         * pins it.
         */
        internal fun savedLengthMismatch(savedLength: Long, total: Long): Boolean =
            savedLength >= 0 && savedLength != total

        /**
         * 3 Dec 2026 (inventory 1-20): the single path's post-write gate, as one pure decision —
         * the same sequence [downloadSingle] runs after the write loop, so a unit test pins the
         * order: the byte-count/content-type defect first, then the container sniff, then the
         * saved-length check the segmented merge already had (1-18). A measurable mismatch
         * between the file on disk and the total is a failed save, never READY — the byte
         * counter can claim the total while the file lands short. Null means the file may be
         * finalised and marked READY. (finalizeOutput stays in the service: it is a MediaStore
         * write, not a decision.)
         */
        internal data class SinglePathGateFailure(val message: String, val kind: String)

        internal fun singlePathGateFailure(
            downloaded: Long,
            total: Long,
            contentType: String,
            fileName: String,
            headBytes: ByteArray,
            savedLength: Long,
            streamEndedCleanly: Boolean = false,
        ): SinglePathGateFailure? {
            completionDefect(downloaded, total, contentType, fileName, streamEndedCleanly)?.let {
                return SinglePathGateFailure(it, DeviceDownloadErrorKind.INCOMPLETE_FILE)
            }
            if (!containerHeadLooksLikeVideo(headBytes)) {
                return SinglePathGateFailure("Saved file is not a playable video.", DeviceDownloadErrorKind.INCOMPLETE_FILE)
            }
            // 9 Dec 2026 (unknown-size completion, G6): with no declared
            // total the file on disk must match the bytes the transfer
            // actually wrote — there is no total to match against, and
            // comparing against 0 would fail every unknown-size save.
            val expectedLength = if (total > 0) total else downloaded
            if (savedLengthMismatch(savedLength, expectedLength)) {
                return SinglePathGateFailure("Saved file is $savedLength of $expectedLength bytes.", DeviceDownloadErrorKind.SAVE_FAILED)
            }
            return null
        }

        /**
         * The total a download reports and proves coverage against: the
         * descriptor's `file_size_bytes` when the resolve named one, the
         * transport's total otherwise. A fetched file's Content-Range must
         * never override the descriptor — the 3 Dec re-test showed a 25.59 GB
         * BluRay's Content-Range producing a 27.5 GB total for a ~997 MB file.
         */
        internal fun effectiveDownloadTotal(descriptorTotal: Long, transportTotal: Long): Long =
            if (descriptorTotal > 0) descriptorTotal else transportTotal

        /**
         * True when the fetched file provably differs from the descriptor's
         * file: both totals known and unequal. The segmented path makes the
         * same call at its probe.
         */
        internal fun transportTotalMismatch(descriptorTotal: Long, transportTotal: Long): Boolean =
            descriptorTotal > 0 && transportTotal > 0 && transportTotal != descriptorTotal

        fun start(context: Context, id: String) {
            val intent = Intent(context, DownloadService::class.java)
                .setAction(ACTION_START)
                .putExtra(EXTRA_ID, id)
            ContextCompat.startForegroundService(context, intent)
        }

        /** Data Saver mode (Dec 2026): tap-to-override — start a deferred download now. */
        fun startNow(context: Context, id: String) {
            val intent = Intent(context, DownloadService::class.java)
                .setAction(ACTION_START_NOW)
                .putExtra(EXTRA_ID, id)
            ContextCompat.startForegroundService(context, intent)
        }

        fun pause(context: Context, id: String) {
            val intent = Intent(context, DownloadService::class.java)
                .setAction(ACTION_PAUSE)
                .putExtra(EXTRA_ID, id)
            runCatching { context.startService(intent) }
        }

        fun cancel(context: Context, id: String) {
            val intent = Intent(context, DownloadService::class.java)
                .setAction(ACTION_CANCEL)
                .putExtra(EXTRA_ID, id)
            runCatching { context.startService(intent) }
        }
    }
}
