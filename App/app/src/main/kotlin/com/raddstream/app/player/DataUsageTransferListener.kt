package com.raddstream.app.player

import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.TransferListener
import com.raddstream.app.data.DataUsageTracker
import dagger.hilt.EntryPoint
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent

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
 * WHY NO DELTA MATH: [onBytesTransferred] already reports the bytes
 * of this one read — "the number of bytes transferred since the
 * previous call to this method" — so each network report is recorded
 * as-is. There is no per-source state to keep, and no
 * `onTransferError`: Media3's TransferListener has only the four
 * methods here (no error callback), so a failed transfer simply
 * stops reporting bytes.
 */
@OptIn(UnstableApi::class)
class DataUsageTransferListener(
    private val tracker: DataUsageTracker,
) : TransferListener {

    override fun onTransferInitializing(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
        // Nothing to count yet — the transfer has not moved a byte.
    }

    override fun onTransferStart(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
        // Nothing to count yet — the transfer has not moved a byte.
    }

    override fun onBytesTransferred(
        source: DataSource,
        dataSpec: DataSpec,
        isNetwork: Boolean,
        bytesTransferred: Int,
    ) {
        if (!isNetwork) return
        if (bytesTransferred > 0) {
            tracker.recordStreamed(bytesTransferred.toLong())
        }
    }

    override fun onTransferEnd(source: DataSource, dataSpec: DataSpec, isNetwork: Boolean) {
        // Nothing to count — the bytes were recorded as they arrived.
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
