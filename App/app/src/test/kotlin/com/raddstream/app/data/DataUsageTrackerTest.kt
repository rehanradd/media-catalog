package com.raddstream.app.data

import android.net.Uri
import androidx.media3.datasource.ByteArrayDataSource
import androidx.media3.datasource.DataSpec
import androidx.test.core.app.ApplicationProvider
import com.raddstream.app.player.DataUsageTransferListener
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Data Saver mode (Dec 2026): the usage tracker counts what the network
 * actually delivered, session and all-time, streamed and downloaded
 * separately — and persists the all-time totals only in 1 MB steps, so a
 * hot path never writes per segment.
 *
 * The repository is the real one (Robolectric Application context), so the
 * flush path writes through the real DataStore. The store is the shared
 * singleton, so every assertion reads a baseline first and asserts a
 * DELTA — an absolute would fail whenever another test class ran first.
 */
@RunWith(RobolectricTestRunner::class)
class DataUsageTrackerTest {

    private lateinit var scope: CoroutineScope
    private lateinit var settings: ServerSettingsRepository
    private lateinit var tracker: DataUsageTracker

    @Before
    fun setUp() {
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        settings = ServerSettingsRepository(ApplicationProvider.getApplicationContext())
        tracker = DataUsageTracker(settings, scope)
    }

    @After
    fun tearDown() {
        scope.cancel()
    }

    @Test
    fun `session counters accumulate streamed and downloaded bytes separately`() {
        tracker.recordStreamed(1_500_000L)
        tracker.recordStreamed(500_000L)
        tracker.recordDownloaded(3_000_000L)

        assertEquals(2_000_000L, tracker.sessionUsage.value.sessionStreamedBytes)
        assertEquals(3_000_000L, tracker.sessionUsage.value.sessionDownloadedBytes)
    }

    @Test
    fun `non-positive bytes are ignored`() {
        tracker.recordStreamed(0L)
        tracker.recordStreamed(-100L)
        tracker.recordDownloaded(0L)
        tracker.recordDownloaded(-100L)

        assertEquals(0L, tracker.sessionUsage.value.sessionStreamedBytes)
        assertEquals(0L, tracker.sessionUsage.value.sessionDownloadedBytes)
    }

    @Test
    fun `flush persists only the totals that crossed one megabyte`() = runBlocking {
        val streamedBaseline = settings.dataUsageStreamedBytes.first()
        val downloadedBaseline = settings.dataUsageDownloadedBytes.first()

        // 1.5 MB streamed crosses the threshold; 0.5 MB downloaded does not.
        tracker.recordStreamed(1_500_000L)
        tracker.recordDownloaded(500_000L)
        tracker.flush()

        withTimeout(5_000L) {
            settings.dataUsageStreamedBytes.first { it >= streamedBaseline + 1_500_000L }
        }
        assertEquals(streamedBaseline + 1_500_000L, settings.dataUsageStreamedBytes.first())
        assertEquals(downloadedBaseline, settings.dataUsageDownloadedBytes.first())

        // Another 0.6 MB downloaded tips the pending 0.5 MB over 1 MB,
        // so the next flush writes the whole 1.1 MB, not just the new 0.6.
        tracker.recordDownloaded(600_000L)
        tracker.flush()

        withTimeout(5_000L) {
            settings.dataUsageDownloadedBytes.first { it >= downloadedBaseline + 1_100_000L }
        }
        assertEquals(downloadedBaseline + 1_100_000L, settings.dataUsageDownloadedBytes.first())
    }

    @Test
    fun `the transfer listener counts network deltas only, never cache hits`() {
        val listener = DataUsageTransferListener(tracker)
        val source = ByteArrayDataSource(byteArrayOf())
        val spec = DataSpec(Uri.parse("https://example.com/video.mp4"))

        // Two network reports for one source: the second is a cumulative
        // total, so only the delta counts.
        listener.onBytesTransferred(source, spec, isNetwork = true, bytesTransferred = 1_000)
        listener.onBytesTransferred(source, spec, isNetwork = true, bytesTransferred = 2_500)
        assertEquals(2_500L, tracker.sessionUsage.value.sessionStreamedBytes)

        // A cache hit for the same source moves no network bytes.
        listener.onBytesTransferred(source, spec, isNetwork = false, bytesTransferred = 9_999)
        assertEquals(2_500L, tracker.sessionUsage.value.sessionStreamedBytes)

        // After the transfer ends the source is forgotten: a fresh report
        // for it starts from zero instead of diffing against the old total.
        listener.onTransferEnd(source, spec, isNetwork = true)
        listener.onBytesTransferred(source, spec, isNetwork = true, bytesTransferred = 400)
        assertEquals(2_900L, tracker.sessionUsage.value.sessionStreamedBytes)
    }
}
