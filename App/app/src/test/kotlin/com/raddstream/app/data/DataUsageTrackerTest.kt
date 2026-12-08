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
 * separately — the hot path auto-flushes only in 1 MB steps, so a
 * segment read never writes per call, and an explicit flush writes
 * whatever is pending, so nothing is lost when playback ends or a
 * download completes.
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
    fun `flush persists whatever is pending, including sub-threshold bytes`() = runBlocking {
        val streamedBaseline = settings.dataUsageStreamedBytes.first()
        val downloadedBaseline = settings.dataUsageDownloadedBytes.first()

        // 1.5 MB streamed crosses the auto-flush threshold; 0.5 MB
        // downloaded does not — but an explicit flush writes both, so
        // nothing is lost when playback ends or a download completes.
        // (The 1 MB threshold only gates the hot-path auto-flush; flush
        // itself persists whatever is pending. CI 47964420780 caught a
        // test that asserted the opposite.)
        // Awaiting the flush jobs is the only deterministic wait:
        // polling the DataStore flow with a timeout flaked twice in CI
        // (47966823562 at 5 s, 47969230434 at 30 s) even though the
        // write itself is correct — the fire-and-forget launch gives
        // the test nothing to wait on. Joining the jobs awaits the
        // DataStore edit itself, so the reads below see the written
        // totals at once.
        val autoFlush = tracker.recordStreamed(1_500_000L)
        tracker.recordDownloaded(500_000L)
        val explicitFlush = tracker.flush()
        withTimeout(30_000L) {
            autoFlush?.join()
            explicitFlush?.join()
        }
        assertEquals(streamedBaseline + 1_500_000L, settings.dataUsageStreamedBytes.first())
        assertEquals(downloadedBaseline + 500_000L, settings.dataUsageDownloadedBytes.first())

        // Another 0.6 MB downloaded: the next flush writes it, so the
        // total reaches 1.1 MB.
        tracker.recordDownloaded(600_000L)
        withTimeout(30_000L) {
            tracker.flush()?.join()
        }
        assertEquals(downloadedBaseline + 1_100_000L, settings.dataUsageDownloadedBytes.first())
    }

    @Test
    fun `the transfer listener counts network deltas only, never cache hits`() {
        val listener = DataUsageTransferListener(tracker)
        // The array must be non-empty: ByteArrayDataSource rejects an
        // empty one (IllegalArgumentException, CI 47964420780). The
        // listener never reads from the source — it is only an identity
        // for the callback — so the contents do not matter.
        val source = ByteArrayDataSource(byteArrayOf(1, 2, 3))
        val spec = DataSpec(Uri.parse("https://example.com/video.mp4"))

        // Media3 reports the bytes of each read, not a running total,
        // so every network report adds its own bytes.
        listener.onBytesTransferred(source, spec, isNetwork = true, bytesTransferred = 1_000)
        listener.onBytesTransferred(source, spec, isNetwork = true, bytesTransferred = 2_500)
        assertEquals(3_500L, tracker.sessionUsage.value.sessionStreamedBytes)

        // A cache hit for the same source moves no network bytes.
        listener.onBytesTransferred(source, spec, isNetwork = false, bytesTransferred = 9_999)
        assertEquals(3_500L, tracker.sessionUsage.value.sessionStreamedBytes)

        // A later report for the same source is just another read: it
        // adds its own bytes, with no per-source state to forget.
        listener.onTransferEnd(source, spec, isNetwork = true)
        listener.onBytesTransferred(source, spec, isNetwork = true, bytesTransferred = 400)
        assertEquals(3_900L, tracker.sessionUsage.value.sessionStreamedBytes)
    }
}
