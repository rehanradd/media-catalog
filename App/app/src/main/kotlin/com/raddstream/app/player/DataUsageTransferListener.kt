package com.raddstream.app.player

import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.TransferListener
import com.raddstream.app.data.DataUsageTracker
import dagger.hilt.EntryPoint
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap

/**
 * Data Saver mode — the streaming byte counter (Dec 2026).
 *
 * Attached to the player's HTTP data source factory, this counts the
 * bytes the network actually delivered while a title plays. Only
 * network transfers are counted (`isNetwork`): a segment served from
 * the playback cache cost no internet, so it is not in here — and a
 * local file (a download played offline) never reaches this listener
 * at all, because it is read by the local scheme, not the HTTP leg.
 *
 * WHY THE DELTA: [onBytesTransferred] reports the *cumulative* bytes
 * for the transfer so far, not the bytes of this one read, so the
 * listener remembers the last cumulative value per source and records
 * only the increase. A source is one DataSource instance (one segment,
 * one manifest), so the map stays tiny and entries are dropped the
 * moment the transfer ends or errors.
 */
class DataUsageTransferListener(
    private val tracker: DataUsageTracker,
) : TransferListener {

    private val lastBytesBySource = ConcurrentHashMap<DataSource, Long>()

    override fun onTransferInitializing(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
        // Nothing to count yet — the transfer has not moved a byte.
    }

    override fun onTransferStart(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
        lastBytesBySource[source] = 0L
    }

    override fun onBytesTransferred(
        source: DataSource,
        dataSpec: DataSpec,
        isNetwork: Boolean,
        bytesTransferred: Int,
    ) {
        if (!isNetwork) return
        val last = lastBytesBySource[source] ?: 0L
        // The cumulative total is an Int per transfer; the tracker counts
        // Longs, so the delta is widened here — a single segment never
        // approaches 2 GB, and the widening is exact below that.
        val delta = bytesTransferred.toLong() - last
        if (delta > 0L) {
            tracker.recordStreamed(delta)
            lastBytesBySource[source] = bytesTransferred.toLong()
        }
    }

    override fun onTransferEnd(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
        lastBytesBySource.remove(source)
    }

    override fun onTransferError(
        source: DataSource,
        dataSpec: DataSpec,
        isNetwork: Boolean,
        exception: IOException,
    ) {
        lastBytesBySource.remove(source)
    }
}

/**
 * Hilt entry point for [DataUsageTracker]: PlaybackService is a plain
 * MediaSessionService Hilt cannot reach, so it takes the tracker through
 * the Application (the same shape as [ImageSizingEntryPoint]).
 */
@EntryPoint
@InstallIn(SingletonComponent::class)
interface DataUsageEntryPoint {
    fun dataUsageTracker(): DataUsageTracker
}
