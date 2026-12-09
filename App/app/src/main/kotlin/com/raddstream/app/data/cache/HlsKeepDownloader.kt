package com.raddstream.app.data.cache

import android.content.Context
import androidx.annotation.OptIn
import androidx.media3.common.MimeTypes
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource
import androidx.media3.exoplayer.offline.Download
import androidx.media3.exoplayer.offline.DownloadManager
import androidx.media3.exoplayer.offline.DownloadRequest
import androidx.media3.exoplayer.offline.DownloadService
import com.raddstream.app.player.GATE_REFUSED_HTTP_STATUS
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlin.coroutines.coroutineContext

/** What one HLS keep's Media3 download is doing, in our own words. */
enum class HlsKeepDownloadState {
    NOT_STARTED, QUEUED, DOWNLOADING, PAUSED, COMPLETED, FAILED,
}

/** Terminal outcome of driving one HLS keep to completion (or giving up on it). */
sealed interface HlsKeepDriveOutcome {
    data class Completed(val bytesDownloaded: Long) : HlsKeepDriveOutcome
    /** Transient failure — the coordinator retries with backoff. */
    data class Failed(val reason: String) : HlsKeepDriveOutcome
    /** The manifest URL rotted — the coordinator re-resolves and resumes. */
    data object SourceDead : HlsKeepDriveOutcome
    /** Our own redirector refused the rung (quality gate 402) — not retryable. */
    data object Gated : HlsKeepDriveOutcome
    /**
     * The manager called this COMPLETED, but the keep has no playable bytes
     * or manifest (1-20) — the partial keep was removed; do not retry.
     */
    data object CompletionGateFailed : HlsKeepDriveOutcome
}

/**
 * The evidence a Media3 download is a keep the player can actually open.
 * (1-20) A download the manager calls COMPLETED with no bytes, no manifest
 * URL, or fewer bytes than the manifest declared is not a keep — it is a
 * playlist pointer that never landed, and marking it READY is the "1 KB"
 * row that plays nothing. Pure, so a unit test pins it.
 */
data class HlsKeepCompletionEvidence(
    val isComplete: Boolean,
    val bytesDownloaded: Long,
    val contentLength: Long,
    val manifestUrl: String?,
) {
    /**
     * True when the keep holds real media and an address the player can
     * open: complete, with bytes, with a manifest URL, and — when the
     * manifest declared a total — with at least that many bytes stored.
     * A manifest is text and never reaches
     * [KeepIdentity.PLAYLIST_SIZE_CEILING_BYTES]; a keep at or below that
     * holds no media, only the playlist.
     */
    val isPlayable: Boolean
        get() = isComplete &&
            bytesDownloaded > KeepIdentity.PLAYLIST_SIZE_CEILING_BYTES &&
            !manifestUrl.isNullOrBlank() &&
            (contentLength < 0L || bytesDownloaded >= contentLength)
}

/**
 * The bridge between [CacheCoordinator] and Media3's [DownloadManager] for
 * manifest keeps — HLS (R3 — the MochiTV model) and, since 9 Dec 2026 (G4),
 * DASH. The two kinds differ only in the request mime (see [enqueue]):
 * the manager builds a DashDownloader for a DASH manifest and an
 * HlsDownloader for an HLS playlist, and both write into the same shared
 * cache ([MediaDownloadCache]) the player reads offline from.
 *
 * One Media3 download per keep, id = the keep's [CacheTaskEntity.sourceKey]:
 * the manager fetches the manifest + segments, retries each segment with
 * backoff, persists its own resume state in its database (the aria2
 * control-file lesson, built in), and reassembles the segments — a completed
 * download plays offline through the shared cache ([MediaDownloadCache]).
 *
 * What this deliberately does NOT replace: the auto-preview HLS path
 * ([HlsAheadBuffer]) still drives playhead-ahead buffering, and progressive
 * files still go through [AheadFetcher]. Only a user-requested FULL_DOWNLOAD
 * manifest keep goes through here — the row the viewer tapped "keep" on.
 * A DASH preview has no ahead buffer at all (the HLS buffer only parses
 * m3u8); Media3's own load control buffers ahead while a DASH title plays.
 *
 * Pause is a stop reason, not a delete: [pause] sets
 * [STOP_REASON_USER_PAUSED] on the download (bytes stay in the cache) and
 * [drive] clears it on resume, so a paused keep resumes from its segments.
 * Cancel removes the download — and with it, its cached bytes.
 */
@OptIn(UnstableApi::class)
class HlsKeepDownloader(private val context: Context) {

    private val appContext: Context = context.applicationContext

    /** Last failure exception per download id, for classifying 402/404/410. */
    private val lastErrors = ConcurrentHashMap<String, Exception?>()

    private val manager: DownloadManager
        get() = MediaDownloadCache.get(appContext).downloadManager

    init {
        // One listener per process (this class is a Hilt @Singleton): it only
        // records the failure exception, so the drive loop can tell a gated
        // rung from a rotted URL from a transient network failure.
        runCatching {
            manager.addListener(object : DownloadManager.Listener {
                override fun onDownloadChanged(
                    downloadManager: DownloadManager,
                    download: Download,
                    finalException: Exception?,
                ) {
                    if (finalException != null) {
                        lastErrors[download.request.id] = finalException
                    }
                }
            })
        }
    }

    /**
     * Enqueue (or resume) the manifest keep for [sourceKey] from [manifestUrl].
     *
     * The [mimeType] is what picks the downloader inside Media3's
     * DownloadManager — APPLICATION_MPD for a DASH manifest (DashDownloader),
     * APPLICATION_M3U8 for an HLS playlist (HlsDownloader). It must name the
     * manifest that is actually at the URL: a DASH manifest enqueued with
     * the HLS mime would be parsed as a playlist and fail (G4, 9 Dec 2026).
     */
    fun enqueue(sourceKey: String, manifestUrl: String, mimeType: String = MimeTypes.APPLICATION_M3U8): Boolean {
        val request = downloadRequestFor(sourceKey, manifestUrl, mimeType)
        runCatching {
            DownloadService.sendAddDownload(
                appContext,
                Media3HlsDownloadService::class.java,
                request,
                /* foreground = */ true,
            )
        }
        // The service intent is fire-and-forget: it is only *sent* here,
        // and the manager sees the request only when the service's
        // onStartCommand runs. Under Robolectric the intent is recorded
        // but never delivered (ShadowInstrumentation.startService never
        // creates the service), so the download never lands in the index
        // and drive() polls NOT_STARTED until it times out — CI
        // 48212674158 sat 30 s on manifest_enqueue_failed in both drive
        // tests, with no compile error at all. Verify the download
        // landed; if not, add it to the manager directly — the same call
        // the service makes in onStartCommand. A second add for an id the
        // service already added merges instead of duplicating
        // (DownloadManager merges by id), so the direct add is safe on a
        // device where the service was merely slow.
        return runCatching {
            if (manager.downloadIndex.getDownload(sourceKey) == null) {
                manager.addDownload(request)
            }
            // The manager starts paused and only the service's onCreate
            // resumes it — which never runs when the intent was dropped.
            // A keep that was explicitly enqueued must run, so resume
            // here. This is a no-op when the service already resumed it,
            // and it touches no per-download stop reason (a user-paused
            // keep stays paused); nothing in the app ever pauses the
            // manager, so there is no pause to override.
            manager.resumeDownloads()
            true
        }.getOrDefault(false)
    }

    /** Current state of one keep's Media3 download, or NOT_STARTED when there is none. */
    fun stateFor(sourceKey: String): HlsKeepDownloadState {
        val download = manager.downloadIndex.getDownload(sourceKey) ?: return HlsKeepDownloadState.NOT_STARTED
        return mapHlsKeepState(download.state, download.stopReason)
    }

    /** True when the Media3 download for [sourceKey] is complete — playable offline. */
    fun isComplete(sourceKey: String): Boolean =
        manager.downloadIndex.getDownload(sourceKey)?.state == Download.STATE_COMPLETED

    /** Bytes downloaded so far for one keep, or 0 when there is no download. */
    fun bytesDownloaded(sourceKey: String): Long =
        manager.downloadIndex.getDownload(sourceKey)?.bytesDownloaded ?: 0L

    /**
     * The manifest URL the manager actually fetched for [sourceKey] — the
     * address the player must open for the cache to hit. The task row's
     * `currentUrl` may have been re-resolved since the download was
     * enqueued; the request URI is the one the cache keyed on.
     */
    fun manifestUrlFor(sourceKey: String): String? =
        manager.downloadIndex.getDownload(sourceKey)?.request?.uri?.toString()

    /** The completion evidence for one keep's Media3 download — blank (unplayable) when there is none. */
    fun completionEvidence(sourceKey: String): HlsKeepCompletionEvidence =
        evidenceFor(manager.downloadIndex.getDownload(sourceKey))

    /** Stop one keep's download, keeping its bytes for a later resume. */
    fun pause(sourceKey: String) {
        runCatching {
            DownloadService.sendSetStopReason(
                appContext,
                Media3HlsDownloadService::class.java,
                sourceKey,
                STOP_REASON_USER_PAUSED,
                /* foreground = */ false,
            )
        }
    }

    /** Remove one keep's download and its cached bytes. */
    fun remove(sourceKey: String) {
        lastErrors.remove(sourceKey)
        runCatching {
            DownloadService.sendRemoveDownload(
                appContext,
                Media3HlsDownloadService::class.java,
                sourceKey,
                /* foreground = */ false,
            )
        }.onFailure {
            runCatching { manager.removeDownload(sourceKey) }
        }
    }

    /**
     * Drive one manifest keep (HLS or DASH) until it completes or fails, polling the manager.
     * Progress reports (downloaded, total) to [onProgress] for the task row.
     * Cancellation stops the Media3 download (bytes kept) and rethrows, so
     * the coordinator's pause/pre-empt keeps its meaning.
     *
     * [mimeType] must be the manifest's own mime (see [enqueue]): it is
     * what the manager's downloader factory keys off, so a DASH keep
     * driven with the HLS mime would fetch its .mpd through the HLS
     * downloader and fail.
     */
    suspend fun drive(
        task: CacheTaskEntity,
        mimeType: String = MimeTypes.APPLICATION_M3U8,
        onProgress: suspend (downloadedBytes: Long, totalBytes: Long) -> Unit,
    ): HlsKeepDriveOutcome {
        val id = task.sourceKey
        val existing = manager.downloadIndex.getDownload(id)
        when {
            existing == null -> {
                // Absent from the index — never added, or removed entirely
                // (Media3 has no STATE_REMOVED; a removed download is gone).
                if (!enqueue(id, task.currentUrl, mimeType)) {
                    return HlsKeepDriveOutcome.Failed("manifest_enqueue_failed")
                }
            }
            existing.state == Download.STATE_FAILED -> {
                // Re-adding the same id resumes from the segments already in
                // the cache — a failed download is not a lost download.
                if (!enqueue(id, task.currentUrl, mimeType)) {
                    return HlsKeepDriveOutcome.Failed("manifest_enqueue_failed")
                }
            }
            existing.stopReason != Download.STOP_REASON_NONE -> {
                runCatching {
                    DownloadService.sendSetStopReason(
                        appContext,
                        Media3HlsDownloadService::class.java,
                        id,
                        Download.STOP_REASON_NONE,
                        /* foreground = */ true,
                    )
                }
            }
            existing.state == Download.STATE_COMPLETED -> {
                return gatedCompleted(id, existing)
            }
        }
        var notStartedPolls = 0
        try {
            while (true) {
                coroutineContext.ensureActive()
                val download = manager.downloadIndex.getDownload(id)
                val state = download?.let { mapHlsKeepState(it.state, it.stopReason) }
                    ?: HlsKeepDownloadState.NOT_STARTED
                when (state) {
                    HlsKeepDownloadState.COMPLETED -> {
                        return gatedCompleted(id, download!!)
                    }
                    HlsKeepDownloadState.FAILED -> {
                        return classifyFailure(id, download!!)
                    }
                    HlsKeepDownloadState.NOT_STARTED -> {
                        if (++notStartedPolls > MAX_NOT_STARTED_POLLS) {
                            return HlsKeepDriveOutcome.Failed("manifest_enqueue_failed")
                        }
                    }
                    else -> {
                        onProgress(
                            download!!.bytesDownloaded,
                            download.contentLength.coerceAtLeast(0L),
                        )
                    }
                }
                delay(POLL_INTERVAL_MS)
            }
        } catch (cancelled: CancellationException) {
            // A pause or pre-empt stops the download but keeps its bytes —
            // the next drive clears the stop reason and resumes from them.
            pause(id)
            throw cancelled
        }
    }

    /**
     * The 1-20 completion gate, at the moment Media3 reports COMPLETED: a
     * download with no playable bytes or no manifest is a playlist pointer,
     * not a keep. Remove the husk so it never reads READY, and fail
     * outright — a retry would only re-download the same husk.
     */
    private fun gatedCompleted(id: String, download: Download): HlsKeepDriveOutcome {
        val evidence = evidenceFor(download)
        if (!evidence.isPlayable) {
            remove(id)
            return HlsKeepDriveOutcome.CompletionGateFailed
        }
        return HlsKeepDriveOutcome.Completed(download.bytesDownloaded)
    }

    private fun evidenceFor(download: Download?): HlsKeepCompletionEvidence =
        HlsKeepCompletionEvidence(
            isComplete = download?.state == Download.STATE_COMPLETED,
            bytesDownloaded = download?.bytesDownloaded ?: 0L,
            contentLength = download?.contentLength ?: -1L,
            manifestUrl = download?.request?.uri?.toString(),
        )

    /**
     * Classify a failed download from the exception the listener recorded.
     * A 402 with no bytes yet is OUR gate refusing the manifest (the
     * manifest is the first fetch — a segment 402 arrives after bytes
     * exist); 404/410/403 is a rotted URL; anything else is transient.
     */
    private fun classifyFailure(id: String, download: Download): HlsKeepDriveOutcome {
        val code = (lastErrors[id] as? HttpDataSource.InvalidResponseCodeException)?.responseCode
        return when {
            code == GATE_REFUSED_HTTP_STATUS && download.bytesDownloaded == 0L ->
                HlsKeepDriveOutcome.Gated
            code == 404 || code == 410 || code == 403 -> HlsKeepDriveOutcome.SourceDead
            else -> HlsKeepDriveOutcome.Failed("manifest_failed")
        }
    }

    companion object {
        /**
         * The Media3 download request for one manifest keep. Pure, so a
         * unit test pins the mime without a DownloadManager: the mime is
         * the whole of the HLS/DASH split — the manager's downloader
         * factory builds a DashDownloader for APPLICATION_MPD and an
         * HlsDownloader for APPLICATION_M3U8, so a DASH request carrying
         * the HLS mime would fetch an .mpd through the wrong downloader.
         */
        internal fun downloadRequestFor(
            sourceKey: String,
            manifestUrl: String,
            mimeType: String,
        ): DownloadRequest =
            DownloadRequest.Builder(sourceKey, android.net.Uri.parse(manifestUrl))
                .setMimeType(mimeType)
                .build()

        /** Stop reason for a user-paused keep — any non-zero app reason pauses the download. */
        const val STOP_REASON_USER_PAUSED = 1

        private const val POLL_INTERVAL_MS = 1_000L

        /** How long the drive waits for the manager to register a new download (~30 s). */
        private const val MAX_NOT_STARTED_POLLS = 30

        /**
         * Pure Media3-state mapping, kept testable without a [DownloadManager]:
         * a stopped download reads PAUSED (not DOWNLOADING), and anything
         * that is not in flight reads NOT_STARTED so the drive re-adds it.
         */
        internal fun mapHlsKeepState(state: Int, stopReason: Int): HlsKeepDownloadState = when (state) {
            Download.STATE_COMPLETED -> HlsKeepDownloadState.COMPLETED
            Download.STATE_FAILED -> HlsKeepDownloadState.FAILED
            Download.STATE_QUEUED, Download.STATE_RESTARTING -> HlsKeepDownloadState.QUEUED
            Download.STATE_DOWNLOADING ->
                if (stopReason != Download.STOP_REASON_NONE) HlsKeepDownloadState.PAUSED
                else HlsKeepDownloadState.DOWNLOADING
            // STOPPED, REMOVING, and anything else: no download is in
            // flight. (Media3 1.3.1 has no STATE_REMOVED — a removed
            // download is simply absent from the index, and the caller
            // reads NOT_STARTED for it through the null path.)
            else -> HlsKeepDownloadState.NOT_STARTED
        }
    }
}
