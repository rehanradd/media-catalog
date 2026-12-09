package com.raddstream.app.data.downloads

import android.app.Application
import android.content.Context
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.local.AppDatabase
import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.RaddStreamApi
import com.raddstream.app.network.models.StreamResponse
import com.raddstream.app.sync.SyncAccountRepository
import java.lang.reflect.Proxy
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.shadows.ShadowStatFs
import kotlin.coroutines.Continuation
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED

/**
 * Phase 4 (Downloads #5 + APP-05 §6): a 404/410 retry re-resolves the
 * handle before re-queueing — it never re-GETs the identical dead URL —
 * and a stored raw failure string never reaches the row.
 *
 * Runs on the JVM under Robolectric because this project has no emulator
 * image. Requires an x86_64 runner (robolectric/robolectric#9166).
 */
@RunWith(RobolectricTestRunner::class)
class DeviceDownloadRefreshTest {

    private class FakeApiProvider(
        settingsRepository: ServerSettingsRepository,
        var resolveAnswer: StreamResponse,
    ) : ApiProvider(settingsRepository) {
        var resolveCalls = 0

        override suspend fun current(): RaddStreamApi {
            @Suppress("UNCHECKED_CAST")
            return Proxy.newProxyInstance(
                javaClass.classLoader,
                arrayOf(RaddStreamApi::class.java),
            ) { _, method, args ->
                val continuation = args!!.last() as Continuation<Any?>
                when (method.name) {
                    "resolveStream" -> {
                        resolveCalls++
                        continuation.resume(resolveAnswer)
                    }
                    else -> continuation.resumeWithException(
                        UnsupportedOperationException("unused in this test: ${method.name}"),
                    )
                }
                COROUTINE_SUSPENDED
            } as RaddStreamApi
        }

        override suspend fun currentBaseUrl(): String = "https://catalog.example"
    }

    private lateinit var db: AppDatabase
    private lateinit var provider: FakeApiProvider
    private lateinit var repo: DeviceDownloadsRepository
    private lateinit var app: Application

    private fun goodMeta(handle: String) = StreamResponse(
        success = true,
        streamHandle = handle,
        kind = "direct",
        mimeType = "video/mp4",
        fileSizeBytes = 1_000_000_000L,
    )

    @Before
    fun setUp() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        app = ApplicationProvider.getApplicationContext()
        // DL-1 (7 Dec 2026): enqueue now checks the fit first — ShadowStatFs
        // keys stats off the path string handed to `new StatFs(path)`, and
        // an unregistered path reads 0 bytes free, which would refuse every
        // seed. The repo reads the external files dir (the public Movies
        // volume), so register 4 GiB free there before anything enqueues —
        // far above the 1 GB fake file + 500 MB floor.
        val externalDir = app.getExternalFilesDir(null)?.apply { mkdirs() }
        if (externalDir != null) {
            val bs = ShadowStatFs.BLOCK_SIZE
            val blocks = (4L * 1024 * 1024 * 1024 / bs).toInt()
            ShadowStatFs.registerStats(externalDir.absolutePath, blocks, blocks, blocks)
        }
        val settings = ServerSettingsRepository(context)
        provider = FakeApiProvider(settings, goodMeta("handle-1"))
        db = Room.inMemoryDatabaseBuilder(context, AppDatabase::class.java)
            .allowMainThreadQueries()
            .build()
        // A signed-out account: currentVipPass answers null without any
        // network, so the re-resolve rebuilds the plain redirector URL.
        val syncRepo = SyncAccountRepository(
            provider,
            settings,
            db.favoriteDao(),
            db.unavailableWorkDao(),
            db.syncedProgressDao(),
            CoroutineScope(Dispatchers.Unconfined),
        )
        repo = DeviceDownloadsRepository(context, provider, syncRepo)
    }

    @After
    fun tearDown() {
        db.close()
    }

    /** Seed one entry through the real enqueue path; returns its id. */
    private fun seed(handle: String): String = runBlocking {
        val result = repo.enqueue(handle, "Echoes of Silence", "1080p")
        assertTrue(result is DeviceDownloadResult.Enqueued)
        (result as DeviceDownloadResult.Enqueued).download.id
    }

    /** Consume every service-start intent the seeding left behind. */
    private fun drainStartedServices() {
        while (shadowOf(app).nextStartedService != null) {
            // Loop until the shadow queue is empty.
        }
    }

    @Test
    fun `resume on link_expired re-resolves and resumes from the stored offset when the file is the same`() = runBlocking {
        // 9 Dec 2026 (re-mint, G2): the fresh resolve names the same file
        // (same byte count), so the stored bytes are kept and the download
        // Range-resumes from them instead of restarting from zero.
        val id = seed("handle-1")
        repo.markFailed(id, 450_000_000L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        val callsBefore = provider.resolveCalls
        drainStartedServices()

        repo.requestResume(id)

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.QUEUED, entry.state)
        assertEquals("https://catalog.example/api/v1/download?id=handle-1", entry.url)
        assertEquals(450_000_000L, entry.bytesDownloaded)
        assertNull(entry.errorKind)
        assertEquals(callsBefore + 1, provider.resolveCalls)
        // The service was asked to start the re-queued download.
        val started = shadowOf(app).nextStartedService
        assertEquals("com.raddstream.app.downloads.START", started?.action)
        assertEquals(id, started?.getStringExtra("download_id"))
    }

    @Test
    fun `resume on link_expired restarts from zero when the fresh resolve names a different file`() = runBlocking {
        // 9 Dec 2026 (re-mint, G2): a different byte count is a different
        // file — resuming at the old offset into it would corrupt it — so
        // the offset is dropped and the download restarts from zero.
        val id = seed("handle-1")
        repo.markFailed(id, 450_000_000L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        provider.resolveAnswer = goodMeta("handle-1").copy(fileSizeBytes = 900_000_000L)
        drainStartedServices()

        repo.requestResume(id)

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.QUEUED, entry.state)
        assertEquals("https://catalog.example/api/v1/download?id=handle-1", entry.url)
        assertEquals(0L, entry.bytesDownloaded)
        assertEquals(900_000_000L, entry.bytesTotal)
        assertNull(entry.errorKind)
    }

    @Test
    fun `reMintSameHandle swaps the URL under the stored bytes when the file is the same`() = runBlocking {
        // 9 Dec 2026 (re-mint, G2): the in-flight re-mint — same handle,
        // same file — re-points the row at the fresh URL without touching
        // the offset, the state, or the attempt count, so the service's
        // next Range request continues from the bytes already on disk.
        val id = seed("handle-1")
        repo.markFailed(id, 450_000_000L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        val callsBefore = provider.resolveCalls

        assertTrue(repo.reMintSameHandle(id))

        val entry = repo.entity(id)!!
        assertEquals("https://catalog.example/api/v1/download?id=handle-1", entry.url)
        assertEquals(450_000_000L, entry.bytesDownloaded)
        assertEquals(DeviceDownloadState.FAILED, entry.state)
        assertEquals(1, entry.attempts)
        assertEquals(callsBefore + 1, provider.resolveCalls)
    }

    @Test
    fun `reMintSameHandle refuses a different file and leaves the row untouched`() = runBlocking {
        val id = seed("handle-1")
        repo.markFailed(id, 450_000_000L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        provider.resolveAnswer = goodMeta("handle-1").copy(fileSizeBytes = 900_000_000L)
        val urlBefore = repo.entity(id)!!.url

        assertFalse(repo.reMintSameHandle(id))

        val entry = repo.entity(id)!!
        assertEquals(urlBefore, entry.url)
        assertEquals(450_000_000L, entry.bytesDownloaded)
        assertEquals(DeviceDownloadState.FAILED, entry.state)
    }

    @Test
    fun `reMintSameHandle refuses a row with no bytes worth saving`() = runBlocking {
        val id = seed("handle-1")
        repo.markFailed(id, 0L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        val callsBefore = provider.resolveCalls

        assertFalse(repo.reMintSameHandle(id))

        assertEquals(callsBefore, provider.resolveCalls)
        assertEquals(0L, repo.entity(id)!!.bytesDownloaded)
    }

    @Test
    fun `reMintSameHandle refuses a failed resolve and leaves the row untouched`() = runBlocking {
        val id = seed("handle-1")
        repo.markFailed(id, 450_000_000L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        provider.resolveAnswer = StreamResponse(success = false)
        val urlBefore = repo.entity(id)!!.url

        assertFalse(repo.reMintSameHandle(id))

        val entry = repo.entity(id)!!
        assertEquals(urlBefore, entry.url)
        assertEquals(450_000_000L, entry.bytesDownloaded)
    }

    @Test
    fun `resume on link_expired with a failed resolve stays failed and does not start the service`() =
        runBlocking {
            val id = seed("handle-1")
            repo.markFailed(id, 450_000_000L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
            provider.resolveAnswer = StreamResponse(success = false)
            val callsBefore = provider.resolveCalls
            drainStartedServices()

            repo.requestResume(id)

            val entry = repo.entity(id)!!
            assertEquals(DeviceDownloadState.FAILED, entry.state)
            assertEquals("link_expired", entry.errorKind)
            assertEquals("https://catalog.example/api/v1/download?id=handle-1", entry.url)
            assertEquals(callsBefore + 1, provider.resolveCalls)
            assertNull(shadowOf(app).nextStartedService)
        }

    @Test
    fun `resume on a plain paused entry does not re-resolve`() = runBlocking {
        val id = seed("handle-1")
        repo.markPaused(id, 300_000_000L)
        val callsBefore = provider.resolveCalls

        repo.requestResume(id)

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.QUEUED, entry.state)
        assertEquals(callsBefore, provider.resolveCalls)
        assertEquals("https://catalog.example/api/v1/download?id=handle-1", entry.url)
        // A plain resume keeps its bytes — only a re-resolve restarts.
        assertEquals(300_000_000L, entry.bytesDownloaded)
    }

    @Test
    fun `resume on transfer_failed re-resolves the same handle when no other copy is stored`() = runBlocking {
        // 3 Dec 2026 (Doraemon): a transport stall is the copy's failure,
        // not the link's — the retry re-resolves (not only on
        // link_expired) so it can pick a fresh copy, and restarts from
        // zero because the fresh resolve may name a different file.
        val id = seed("handle-1")
        repo.markFailed(id, 100_000_000L, 1_000_000_000L, "HTTP 500", errorKind = "transfer_failed")
        val callsBefore = provider.resolveCalls
        drainStartedServices()

        repo.requestResume(id)

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.QUEUED, entry.state)
        assertEquals(callsBefore + 1, provider.resolveCalls)
        assertEquals("https://catalog.example/api/v1/download?id=handle-1", entry.url)
        assertEquals(0L, entry.bytesDownloaded)
        assertEquals(2, entry.attempts)
        val started = shadowOf(app).nextStartedService
        assertEquals("com.raddstream.app.downloads.START", started?.action)
        assertEquals(id, started?.getStringExtra("download_id"))
    }

    // DL-1 (7 Dec 2026): the up-front fit check — a download that cannot
    // fit is refused in plain words before any byte moves, instead of
    // dying halfway and reading as a network drop.

    @Test
    fun `enqueue refuses a file that cannot fit, in plain words`() = runBlocking {
        // Shrink the registered free space below the 1 GB fake file + floor.
        // 100 MiB registered; formatBytes is decimal, so the message reads
        // 105 MB — the number the viewer actually sees.
        val externalDir = app.getExternalFilesDir(null)!!
        val bs = ShadowStatFs.BLOCK_SIZE
        val blocks = (100L * 1024 * 1024 / bs).toInt() // 100 MiB free
        ShadowStatFs.registerStats(externalDir.absolutePath, blocks, blocks, blocks)

        val result = repo.enqueue("handle-1", "Echoes of Silence", "1080p")

        assertTrue(result is DeviceDownloadResult.Refused)
        assertEquals(
            "Not enough space. This needs 1.0 GB, you have 105 MB free.",
            (result as DeviceDownloadResult.Refused).message,
        )
        // Nothing was ever enqueued — no row, no service start.
        assertTrue(repo.downloads.value.isEmpty())
        assertNull(shadowOf(app).nextStartedService)
    }

    // DL-7 (7 Dec 2026): a Resume tap that starts nothing answers with an
    // outcome — an exhausted row must not sit unchanged in silence.

    @Test
    fun `resume on an exhausted failed entry answers Exhausted and starts nothing`() = runBlocking {
        val id = seed("handle-1")
        // Five resume/fail cycles take attempts 1 → 6, the cap.
        repeat(5) {
            repo.markFailed(id, 100_000_000L, 1_000_000_000L, "HTTP 500", errorKind = "transfer_failed")
            repo.requestResume(id)
        }
        repo.markFailed(id, 100_000_000L, 1_000_000_000L, "HTTP 500", errorKind = "transfer_failed")
        assertEquals(6, repo.entity(id)!!.attempts)
        val callsBefore = provider.resolveCalls
        drainStartedServices()

        val outcome = repo.requestResume(id)

        assertEquals(DeviceResumeOutcome.Exhausted, outcome)
        assertEquals(DeviceDownloadState.FAILED, repo.entity(id)!!.state)
        // No seventh resolve, no seventh service start.
        assertEquals(callsBefore, provider.resolveCalls)
        assertNull(shadowOf(app).nextStartedService)
    }

    @Test
    fun `resume on transfer_failed fails over to the next stored copy`() = runBlocking {
        // 3 Dec 2026 (Doraemon): the download burned all six attempts on
        // the same stalled copy. The retry now moves to the next copy the
        // quality sheet promised, and the spent copy leaves the list.
        val result = repo.enqueue(
            "handle-1", "Echoes of Silence", "1080p", null,
            listOf("handle-2", "handle-3"),
        )
        assertTrue(result is DeviceDownloadResult.Enqueued)
        val id = (result as DeviceDownloadResult.Enqueued).download.id
        assertEquals(listOf("handle-2", "handle-3"), repo.entity(id)!!.backupHandles)
        repo.markFailed(id, 100_000_000L, 1_000_000_000L, "stalled", errorKind = "transfer_failed")
        provider.resolveAnswer = goodMeta("handle-2")
        val callsBefore = provider.resolveCalls
        drainStartedServices()

        repo.requestResume(id)

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.QUEUED, entry.state)
        assertEquals("handle-2", entry.handle)
        assertEquals("https://catalog.example/api/v1/download?id=handle-2", entry.url)
        assertEquals(listOf("handle-3"), entry.backupHandles)
        assertEquals(0L, entry.bytesDownloaded)
        assertNull(entry.errorKind)
        assertEquals(2, entry.attempts)
        assertEquals(callsBefore + 1, provider.resolveCalls)
        val started = shadowOf(app).nextStartedService
        assertEquals("com.raddstream.app.downloads.START", started?.action)
        assertEquals(id, started?.getStringExtra("download_id"))
    }

    @Test
    fun `resume on transfer_failed with a failed re-resolve stays failed`() = runBlocking {
        val id = seed("handle-1")
        repo.markFailed(id, 100_000_000L, 1_000_000_000L, "stalled", errorKind = "transfer_failed")
        provider.resolveAnswer = StreamResponse(success = false)
        drainStartedServices()

        repo.requestResume(id)

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.FAILED, entry.state)
        assertEquals("transfer_failed", entry.errorKind)
        assertEquals("https://catalog.example/api/v1/download?id=handle-1", entry.url)
        assertNull(shadowOf(app).nextStartedService)
    }

    @Test
    fun `a failed row at the six-attempt cap stays failed and is not re-queued`() = runBlocking {
        // 3 Dec 2026: the cap bounds TOTAL attempts across copies, not
        // six tries on one copy — there is no seventh try.
        val id = seed("handle-1")
        repeat(5) {
            repo.markFailed(id, 100_000_000L, 1_000_000_000L, "stalled", errorKind = "transfer_failed")
            repo.requestResume(id)
            assertEquals(DeviceDownloadState.QUEUED, repo.entity(id)!!.state)
        }
        assertEquals(6, repo.entity(id)!!.attempts)
        repo.markFailed(id, 100_000_000L, 1_000_000_000L, "stalled", errorKind = "transfer_failed")
        drainStartedServices()
        val callsBefore = provider.resolveCalls

        repo.requestResume(id)

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.FAILED, entry.state)
        assertEquals(6, entry.attempts)
        assertEquals(callsBefore, provider.resolveCalls)
        assertNull(shadowOf(app).nextStartedService)
    }

    @Test
    fun `a failure racing a user pause leaves the row paused`() = runBlocking {
        // 3 Dec 2026 (Doraemon): the host-stall failure overwrote the
        // user's PAUSED state with FAILED. A pause is a decision, not a
        // state a racing socket error gets to undo.
        val id = seed("handle-1")
        repo.markPaused(id, 300_000_000L)

        repo.markFailed(id, 300_000_000L, 1_000_000_000L, "stalled", errorKind = "transfer_failed")

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.PAUSED, entry.state)
        assertEquals(300_000_000L, entry.bytesDownloaded)
        assertNull(entry.errorKind)
    }

    @Test
    fun `mega branch attempts the proxy and stays failed when it cannot start`() = runBlocking {
        val id = seed("handle-1")
        repo.markFailed(id, 450_000_000L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        // A decrypting copy with no node id: the proxy refuses immediately
        // (NotMega), with no network — the entry must not be re-queued
        // against a URL the proxy never minted.
        provider.resolveAnswer = goodMeta("handle-1").copy(
            decrypt = "aes-ctr",
            decryptNodeId = null,
            decryptKey = null,
        )
        val callsBefore = provider.resolveCalls

        repo.requestResume(id)

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.FAILED, entry.state)
        assertEquals("link_expired", entry.errorKind)
        assertEquals(callsBefore + 1, provider.resolveCalls)
        assertEquals("https://catalog.example/api/v1/download?id=handle-1", entry.url)
    }

    @Test
    fun `enqueue starts at attempt 1 and each resume counts one more`() = runBlocking {
        // D12: a retry is a counted try — the row names its attempt when it fails.
        val id = seed("handle-1")
        assertEquals(1, repo.entity(id)!!.attempts)
        assertEquals(1, repo.downloads.value.first { it.id == id }.attempts)
        repo.markPaused(id, 300_000_000L)
        repo.requestResume(id)
        assertEquals(2, repo.entity(id)!!.attempts)
        assertEquals(2, repo.downloads.value.first { it.id == id }.attempts)
        // A re-resolved retry counts too.
        repo.markFailed(id, 0L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        repo.requestResume(id)
        assertEquals(3, repo.entity(id)!!.attempts)
        assertEquals(DeviceDownloadState.QUEUED, repo.entity(id)!!.state)
    }

    @Test
    fun `stored raw http text never reaches the row`() = runBlocking {
        val id = seed("handle-1")
        repo.markFailed(id, 100_000_000L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        assertEquals(
            "This copy is no longer available. Retry to get a fresh link.",
            repo.downloads.value.first { it.id == id }.failureReason,
        )
        repo.markFailed(
            id, 100_000_000L, 1_000_000_000L,
            "Unexpected content type: text/html",
            errorKind = "incomplete_file",
        )
        assertEquals(
            "The download stopped before it finished.",
            repo.downloads.value.first { it.id == id }.failureReason,
        )
        // An unclassified failure renders nothing — the generic line
        // stands alone rather than leaking the stored string.
        repo.markFailed(id, 100_000_000L, 1_000_000_000L, "HTTP 500")
        assertNull(repo.downloads.value.first { it.id == id }.failureReason)
        // A PARTIAL row keeps its constructed parts-count sentence: it is
        // viewer words, never an exception message.
        repo.markPartial(id, 750_000_000L, 1_000_000_000L, "3 of 4 parts did not finish.")
        assertEquals(
            "3 of 4 parts did not finish.",
            repo.downloads.value.first { it.id == id }.failureReason,
        )
    }

    @Test
    fun `enqueue with a poster URL stores it and the row carries it`() = runBlocking {
        // D10: the enqueue site knew the poster — the stored row and the
        // emitted row both carry the server's own URL, as-is.
        val poster = "https://catalog.example/posters/echoes.jpg"
        val result = repo.enqueue("handle-1", "Echoes of Silence", "1080p", poster)
        assertTrue(result is DeviceDownloadResult.Enqueued)
        val id = (result as DeviceDownloadResult.Enqueued).download.id
        assertEquals(poster, repo.entity(id)!!.posterUrl)
        assertEquals(poster, repo.downloads.value.first { it.id == id }.posterUrl)
    }

    @Test
    fun `enqueue without a poster URL leaves the row on the initials tile`() = runBlocking {
        // D10: no poster known — the stored row and the emitted row both
        // read null, and the row paints the initials tile.
        val id = seed("handle-1")
        assertNull(repo.entity(id)!!.posterUrl)
        assertNull(repo.downloads.value.first { it.id == id }.posterUrl)
    }

    @Test
    fun `a repeat enqueue of the same handle keeps the stored poster`() = runBlocking {
        // D10: the dedupe path returns the existing entry — its poster
        // survives the second enqueue instead of resetting to null.
        val poster = "https://catalog.example/posters/echoes.jpg"
        val first = repo.enqueue("handle-1", "Echoes of Silence", "1080p", poster)
        assertTrue(first is DeviceDownloadResult.Enqueued)
        val second = repo.enqueue("handle-1", "Echoes of Silence", "1080p")
        assertTrue(second is DeviceDownloadResult.Enqueued)
        val id = (second as DeviceDownloadResult.Enqueued).download.id
        assertEquals(poster, repo.downloads.value.first { it.id == id }.posterUrl)
    }

    @Test
    fun `an old persisted row without the poster field reads as no poster`() {
        // D10: Gson tolerates the missing field on rows persisted before
        // this round — they load with a null poster and keep the tile,
        // exactly like errorKind and attempts before them.
        val oldJson = """[{"id":"old-1","handle":"handle-1","url":"https://catalog.example/d/1","title":"Echoes of Silence","printLabel":"1080p","mimeType":"video/mp4","fileName":"Echoes of Silence.mp4","bytesDownloaded":0,"bytesTotal":1000000000,"state":"QUEUED","enqueuedAt":1,"attempts":1}]"""
        val entries = com.raddstream.app.network.buildRaddGson()
            .fromJson(oldJson, Array<DeviceDownloadEntity>::class.java)
        assertEquals(1, entries.size)
        assertNull(entries[0].posterUrl)
        assertEquals("Echoes of Silence", entries[0].title)
        assertEquals(1, entries[0].attempts)
        // 3 Dec 2026: an old row without the backup-handles field reads
        // as nowhere to fail over to — it keeps the old behaviour.
        assertTrue(entries[0].backupHandles.isEmpty())
    }

    // ── 3 Dec 2026 (inventory 1-1): the download tap that could never start ──
    //
    // The 720p stream descriptor returns kind='url', mime=application/octet-stream
    // — the common uploadflix shape — but videoMime only accepted octet-stream
    // for kinds direct/resolve/download, so every such tap refused as "a web page
    // or a segmented playlist" and never reached /api/v1/download. A banked row
    // stores kind='file' for the same byte endpoint.

    @Test
    fun `a url kind octet-stream descriptor enqueues instead of refusing as a web page`() = runBlocking {
        provider.resolveAnswer = StreamResponse(
            success = true, streamHandle = "handle-1", kind = "url",
            mimeType = "application/octet-stream", fileSizeBytes = 1_045_590_762L,
        )
        val result = repo.enqueue("handle-1", "Doraemon", "720p")
        assertTrue(result is DeviceDownloadResult.Enqueued)
        val id = (result as DeviceDownloadResult.Enqueued).download.id
        assertEquals(1_045_590_762L, repo.entity(id)!!.bytesTotal)
        drainStartedServices()
    }

    @Test
    fun `a file kind octet-stream descriptor enqueues too`() = runBlocking {
        provider.resolveAnswer = StreamResponse(
            success = true, streamHandle = "handle-1", kind = "file",
            mimeType = "application/octet-stream", fileSizeBytes = 1_045_590_762L,
        )
        assertTrue(repo.enqueue("handle-1", "Doraemon", "720p") is DeviceDownloadResult.Enqueued)
        drainStartedServices()
    }

    @Test
    fun `a playlist mime still refuses honestly whatever the kind`() = runBlocking {
        provider.resolveAnswer = StreamResponse(
            success = true, streamHandle = "handle-1", kind = "url",
            mimeType = "application/x-mpegURL", fileSizeBytes = 1_045_590_762L,
        )
        val result = repo.enqueue("handle-1", "Doraemon", "720p")
        assertTrue(result is DeviceDownloadResult.Refused)
        assertTrue(repo.downloads.value.isEmpty())
        assertNull(shadowOf(app).nextStartedService)
    }

    // ── 3 Dec 2026 (inventory 1-2): never fetch a different file than picked ──
    //
    // A 720p press banked a 25.59 GB 1080p BluRay under the 720p link. When the
    // descriptor names a failover substitution — resolved_stream_id is the
    // winner's handle, not the pressed one — the tap refuses before any byte
    // moves, and a re-resolve that substitutes leaves the row failed as it was.

    @Test
    fun `a failover substitution refuses before any byte moves`() = runBlocking {
        provider.resolveAnswer = StreamResponse(
            success = true, streamHandle = "handle-1", kind = "direct",
            mimeType = "video/mp4", fileSizeBytes = 1_000_000_000L,
            failover = true, resolvedStreamId = "winner-handle", resolvedQuality = "1080p",
        )
        val result = repo.enqueue("handle-1", "Doraemon", "720p")
        assertTrue(result is DeviceDownloadResult.Refused)
        assertTrue((result as DeviceDownloadResult.Refused).message.contains("different file"))
        // No row, no service: the refusal happened before anything was stored or started.
        assertTrue(repo.downloads.value.isEmpty())
        assertNull(shadowOf(app).nextStartedService)
    }

    @Test
    fun `a descriptor naming the pressed handle itself still enqueues`() = runBlocking {
        provider.resolveAnswer = StreamResponse(
            success = true, streamHandle = "handle-1", kind = "direct",
            mimeType = "video/mp4", fileSizeBytes = 1_000_000_000L,
            failover = false, resolvedStreamId = "handle-1",
        )
        assertTrue(repo.enqueue("handle-1", "Doraemon", "720p") is DeviceDownloadResult.Enqueued)
        drainStartedServices()
    }

    @Test
    fun `a re-resolve that substitutes a different file leaves the row failed`() = runBlocking {
        val id = seed("handle-1")
        repo.markFailed(id, 450_000_000L, 1_000_000_000L, "HTTP 404", errorKind = "link_expired")
        provider.resolveAnswer = StreamResponse(
            success = true, streamHandle = "handle-1", kind = "direct",
            mimeType = "video/mp4", fileSizeBytes = 1_000_000_000L,
            failover = true, resolvedStreamId = "winner-handle", resolvedQuality = "1080p",
        )
        val callsBefore = provider.resolveCalls
        drainStartedServices()

        repo.requestResume(id)

        val entry = repo.entity(id)!!
        assertEquals(DeviceDownloadState.FAILED, entry.state)
        assertEquals(callsBefore + 1, provider.resolveCalls)
        assertNull(shadowOf(app).nextStartedService)
    }
}
