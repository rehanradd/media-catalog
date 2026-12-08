package com.raddstream.app.data

import com.raddstream.app.di.CacheScope
import java.util.concurrent.atomic.AtomicLong
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

/** One snapshot of data use: this session + all time, streamed + downloaded. */
data class DataUsage(
    val sessionStreamedBytes: Long = 0L,
    val sessionDownloadedBytes: Long = 0L,
    val totalStreamedBytes: Long = 0L,
    val totalDownloadedBytes: Long = 0L,
) {
    val sessionTotalBytes: Long get() = sessionStreamedBytes + sessionDownloadedBytes
    val allTimeTotalBytes: Long get() = totalStreamedBytes + totalDownloadedBytes
}

/**
 * Data Saver mode — the data-usage counter (Dec 2026).
 *
 * The one place that counts the bytes the app itself moves, so the
 * Settings "Data used" readout and the Downloads screen say the same
 * thing. Streamed bytes are network bytes the player pulled (a cache
 * hit is not counted — it cost no internet); downloaded bytes are the
 * bytes a keep actually fetched (resumed bytes count once, in the run
 * that fetched them, because the download hook seeds its counter from
 * the journal's already-downloaded bytes).
 *
 * WHY THIS SHAPE: the [KeepTtlHolder] pattern, copied on purpose — a
 * `@Singleton` the Application starts once, on the app-lifetime
 * [CacheScope]. The session counters live in a [StateFlow] so a screen
 * can collect them; the all-time totals live in DataStore (see
 * [ServerSettingsRepository.addDataUsage]) and are flushed in 1 MB
 * steps, so a hot path (a segment read, a download chunk) never does a
 * DataStore write per call. [flush] also runs when a playback ends and
 * when a download completes, so the stored total does not lag the
 * session by more than the threshold.
 *
 * WHAT IS **NOT** PROMISED: the numbers are approximate, not billing.
 * Bytes still in memory when the process dies are lost, a transfer the
 * counter never saw is not in here, and the player counts what the
 * network delivered — a re-fetch after a stall counts again, because
 * the internet really did carry it twice.
 */
@Singleton
class DataUsageTracker @Inject constructor(
    private val settings: ServerSettingsRepository,
    @CacheScope private val scope: CoroutineScope,
) {

    companion object {
        /** Persist the all-time totals at most once per megabyte of new bytes. */
        const val FLUSH_THRESHOLD_BYTES = 1_000_000L
    }

    private val _sessionUsage = MutableStateFlow(DataUsage())
    /** This session's bytes, live for any screen that collects them. */
    val sessionUsage: StateFlow<DataUsage> = _sessionUsage.asStateFlow()

    /** Bytes recorded since the last flush, per kind. */
    private val pendingStreamed = AtomicLong(0L)
    private val pendingDownloaded = AtomicLong(0L)

    /** Network bytes the player pulled. Call only for real network transfers.
     * Returns the flush job when this record crosses the threshold and
     * starts a flush, else null — callers that only count bytes ignore it;
     * tests join it to await the DataStore write instead of polling. */
    fun recordStreamed(bytes: Long): Job? {
        if (bytes <= 0L) return null
        // Pending first: a flush racing this call must see the bytes,
        // or they wait for the next flush — they are never lost.
        val pending = pendingStreamed.addAndGet(bytes)
        _sessionUsage.update { it.copy(sessionStreamedBytes = it.sessionStreamedBytes + bytes) }
        return if (pending >= FLUSH_THRESHOLD_BYTES) flush() else null
    }

    /** Bytes a keep actually fetched. Call only for newly fetched bytes.
     * Returns the flush job when this record crosses the threshold and
     * starts a flush, else null (see [recordStreamed]). */
    fun recordDownloaded(bytes: Long): Job? {
        if (bytes <= 0L) return null
        val pending = pendingDownloaded.addAndGet(bytes)
        _sessionUsage.update { it.copy(sessionDownloadedBytes = it.sessionDownloadedBytes + bytes) }
        return if (pending >= FLUSH_THRESHOLD_BYTES) flush() else null
    }

    /**
     * Persist whatever is pending to the all-time totals. Safe to call
     * from anywhere, any number of times: a flush that finds nothing
     * pending writes nothing, and two concurrent flushes split the
     * pending bytes between them instead of counting any twice.
     * Returns the write job, or null when nothing was pending — joining
     * it awaits the DataStore write (tests do; production callers ignore
     * it, the write still lands).
     */
    fun flush(): Job? {
        val streamed = pendingStreamed.getAndSet(0L)
        val downloaded = pendingDownloaded.getAndSet(0L)
        if (streamed <= 0L && downloaded <= 0L) return null
        return scope.launch { settings.addDataUsage(streamed, downloaded) }
    }
}
