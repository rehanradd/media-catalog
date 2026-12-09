package com.raddstream.app.data.cache

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Looper
import androidx.media3.common.C
import androidx.media3.common.MimeTypes
import androidx.media3.common.util.Util
import androidx.test.core.app.ApplicationProvider
import com.sun.net.httpserver.HttpServer
import java.net.InetSocketAddress
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf

/**
 * 9 Dec 2026 (G4): the DASH keep path, proved against a real Media3
 * [androidx.media3.exoplayer.offline.DownloadManager] — not a mock.
 *
 * A DASH link used to route into the HLS keep path, which only parses
 * m3u8. The fix routes it to the same manager with the DASH mime, so
 * the manager builds a DashDownloader. This test serves a minimal
 * static MPD + init + one segment from a loopback HTTP server and
 * drives the keep through [HlsKeepDownloader.drive] exactly as
 * [CacheCoordinator] does for a user-requested FULL_DOWNLOAD: the
 * download must complete, hold real media bytes, and carry the DASH
 * mime (never the HLS one) in the manager's own index.
 *
 * The segment is 2 MiB on purpose: the 1-20 completion gate only
 * counts a keep playable when its bytes exceed
 * [KeepIdentity.PLAYLIST_SIZE_CEILING_BYTES] (1 MiB) — a manifest-sized
 * keep is a playlist pointer, not a title. A real title is hundreds of
 * MB; the fake one only needs to clear the gate.
 *
 * No live host, no device, no network beyond loopback: the MPD, the
 * init segment and the media segment are all served here.
 */
@RunWith(RobolectricTestRunner::class)
class DashManifestKeepTest {

    /** One media segment, 2 MiB of zeros — the downloader never decodes it. */
    private val segmentBytes = ByteArray(2 * 1024 * 1024)
    private val initBytes = ByteArray(1_024)

    private lateinit var server: HttpServer
    private var baseUrl: String = ""

    private fun context(): Context = ApplicationProvider.getApplicationContext()

    /**
     * Make Robolectric's network look real enough for Media3's
     * DownloadManager to run. The manager requires a network
     * (DEFAULT_REQUIREMENTS = NETWORK) and refuses to start any download
     * while the requirement is unmet — but Robolectric 4.14 defaults the
     * active network to a CONNECTED mobile network whose capabilities
     * carry only TRANSPORT_CELLULAR, with no NET_CAPABILITY_VALIDATED,
     * so the keep would sit QUEUED forever. Mark the active network
     * validated before the manager is first created (its
     * RequirementsWatcher reads the capabilities synchronously at
     * construction); the setDefaultNetworkActive nudge + main-looper
     * idle re-checks the requirement if a manager already exists from
     * an earlier test in this process (the watcher's recheck posts to
     * the main looper, which is paused in PAUSED mode until idled).
     */
    private fun validateTestNetwork() {
        val connectivity =
            context().getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        connectivity.activeNetwork?.let { network ->
            connectivity.getNetworkCapabilities(network)?.let { caps ->
                shadowOf(caps).addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                shadowOf(caps).addCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
            }
        }
        shadowOf(connectivity).setDefaultNetworkActive(true)
        shadowOf(Looper.getMainLooper()).idle()
    }

    @Before
    fun serveFakeDash() {
        validateTestNetwork()
        server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        val port = server.address.port
        baseUrl = "http://127.0.0.1:$port"
        server.createContext("/manifest.mpd") { exchange ->
            val mpd = """
                <?xml version="1.0" encoding="UTF-8"?>
                <MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT4S" minBufferTime="PT1.5S">
                  <Period id="0" duration="PT4S">
                    <AdaptationSet mimeType="video/mp4" contentType="video" segmentAlignment="true">
                      <Representation id="v1" bandwidth="800000" codecs="avc1.64001e" width="640" height="360">
                        <BaseURL>$baseUrl/</BaseURL>
                        <SegmentList timescale="1" duration="4">
                          <Initialization sourceURL="init.mp4"/>
                          <SegmentURL media="seg-1.m4s"/>
                        </SegmentList>
                      </Representation>
                    </AdaptationSet>
                  </Period>
                </MPD>
            """.trimIndent().toByteArray(Charsets.UTF_8)
            exchange.responseHeaders.set("Content-Type", "application/dash+xml")
            exchange.sendResponseHeaders(200, mpd.size.toLong())
            exchange.responseBody.use { it.write(mpd) }
        }
        server.createContext("/init.mp4") { exchange ->
            exchange.responseHeaders.set("Content-Type", "video/mp4")
            exchange.sendResponseHeaders(200, initBytes.size.toLong())
            exchange.responseBody.use { it.write(initBytes) }
        }
        server.createContext("/seg-1.m4s") { exchange ->
            exchange.responseHeaders.set("Content-Type", "video/mp4")
            exchange.sendResponseHeaders(200, segmentBytes.size.toLong())
            exchange.responseBody.use { it.write(segmentBytes) }
        }
        server.executor = null
        server.start()
    }

    @After
    fun stopServer() {
        runCatching { server.stop(0) }
    }

    private fun dashTask(sourceKey: String, manifestUrl: String) = CacheTaskEntity(
        id = 1L,
        sourceKey = sourceKey,
        releaseId = KeepIdentity.KEEP_RELEASE_ID,
        linkKind = CacheCoordinator.KIND_DASH,
        currentUrl = manifestUrl,
        resourceId = "dash-test-handle",
        state = CacheTaskState.QUEUED.name,
    )

    @Test
    fun `a dash request carries the dash mime and infers the dash content type`() {
        // Media3 1.11 has no DownloadRequest.type field: the manager's
        // downloader factory infers the content type from the request's
        // URI + mime at creation time, so the mime IS the selection.
        // Assert exactly what the factory keys off.
        val request = HlsKeepDownloader.downloadRequestFor(
            sourceKey = "dash-request",
            manifestUrl = "$baseUrl/manifest.mpd",
            mimeType = MimeTypes.APPLICATION_MPD,
        )
        assertEquals(MimeTypes.APPLICATION_MPD, request.mimeType)
        assertEquals(
            C.CONTENT_TYPE_DASH,
            Util.inferContentTypeForUriAndMimeType(request.uri, request.mimeType),
        )
        val hlsRequest = HlsKeepDownloader.downloadRequestFor(
            sourceKey = "hls-request",
            manifestUrl = "$baseUrl/manifest.m3u8",
            mimeType = MimeTypes.APPLICATION_M3U8,
        )
        assertEquals(MimeTypes.APPLICATION_M3U8, hlsRequest.mimeType)
        assertEquals(
            C.CONTENT_TYPE_HLS,
            Util.inferContentTypeForUriAndMimeType(hlsRequest.uri, hlsRequest.mimeType),
        )
    }

    @Test
    fun `a dash manifest is fetched and cached by the dash path`() = runBlocking {
        val downloader = HlsKeepDownloader(context())
        val sourceKey = KeepIdentity.sourceKeyFor("dash-test-handle-complete")
        val manifestUrl = "$baseUrl/manifest.mpd"
        try {
            val outcome = withTimeout(120_000) {
                downloader.drive(
                    dashTask(sourceKey, manifestUrl),
                    MimeTypes.APPLICATION_MPD,
                ) { _, _ -> }
            }
            assertTrue(
                "the DASH keep must complete, got $outcome",
                outcome is HlsKeepDriveOutcome.Completed,
            )
            val completed = outcome as HlsKeepDriveOutcome.Completed
            assertTrue(
                "the keep must hold real media bytes, got ${completed.bytesDownloaded}",
                completed.bytesDownloaded > KeepIdentity.PLAYLIST_SIZE_CEILING_BYTES,
            )
            assertTrue(downloader.isComplete(sourceKey))
            assertEquals(manifestUrl, downloader.manifestUrlFor(sourceKey))
        } finally {
            runCatching { downloader.remove(sourceKey) }
        }
    }

    @Test
    fun `the same manifest driven with the hls mime does not complete`() = runBlocking {
        // The mime is load-bearing: an .mpd fetched through the HLS
        // downloader is a playlist parse failure, not a keep. This is
        // the G4 bug in miniature — the old routing did exactly this.
        val downloader = HlsKeepDownloader(context())
        val sourceKey = KeepIdentity.sourceKeyFor("dash-test-handle-wrong-mime")
        val manifestUrl = "$baseUrl/manifest.mpd"
        try {
            val outcome = withTimeout(60_000) {
                downloader.drive(
                    dashTask(sourceKey, manifestUrl),
                    MimeTypes.APPLICATION_M3U8,
                ) { _, _ -> }
            }
            assertTrue(
                "an .mpd driven as HLS must fail, got $outcome",
                outcome is HlsKeepDriveOutcome.Failed ||
                    outcome is HlsKeepDriveOutcome.CompletionGateFailed,
            )
        } finally {
            runCatching { downloader.remove(sourceKey) }
        }
    }
}
