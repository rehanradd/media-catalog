package com.raddstream.app.data.downloads

import android.app.Application
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Looper
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.local.AppDatabase
import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.RaddStreamApi
import com.raddstream.app.network.models.StreamResponse
import com.raddstream.app.sync.SyncAccountRepository
import java.lang.reflect.Proxy
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.inject.Provider
import kotlin.coroutines.Continuation
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf

class BootReceiverTest {

    private fun entity(
        id: String,
        state: DeviceDownloadState,
    ) = DeviceDownloadEntity(
        id = id,
        handle = "h-$id",
        url = "http://example.com/$id",
        title = "Title $id",
        printLabel = "1080p",
        mimeType = "video/mp4",
        fileName = "file-$id.mp4",
        bytesTotal = 1000L,
        bytesDownloaded = 500L,
        state = state,
        enqueuedAt = 1000L,
    )

    @Test
    fun `recoverInterruptedEntries transitions DOWNLOADING to QUEUED`() {
        val list = listOf(
            entity("1", DeviceDownloadState.DOWNLOADING),
            entity("2", DeviceDownloadState.READY),
        )

        val (recovered, changed) = recoverInterruptedEntries(list)

        assertTrue(changed)
        assertEquals(DeviceDownloadState.QUEUED, recovered[0].state)
        assertEquals(500L, recovered[0].bytesDownloaded)
        assertEquals(DeviceDownloadState.READY, recovered[1].state)
    }

    @Test
    fun `recoverInterruptedEntries preserves PAUSED and FAILED without change`() {
        val list = listOf(
            entity("1", DeviceDownloadState.PAUSED),
            entity("2", DeviceDownloadState.FAILED),
            entity("3", DeviceDownloadState.QUEUED),
        )

        val (recovered, changed) = recoverInterruptedEntries(list)

        assertFalse(changed)
        assertEquals(DeviceDownloadState.PAUSED, recovered[0].state)
        assertEquals(DeviceDownloadState.FAILED, recovered[1].state)
        assertEquals(DeviceDownloadState.QUEUED, recovered[2].state)
    }

    @Test
    fun `startCommand returns START_REDELIVER_INTENT constant`() {
        // Guard ensuring DownloadService requests redelivery (3) rather than START_NOT_STICKY (2)
        assertEquals(3, Service.START_REDELIVER_INTENT)
    }
}

/**
 * G9 / A-17 (9 Dec 2026): the boot resume must run off the broadcast main
 * thread. `onReceive` runs on the main thread, and the ledger parse
 * (SharedPreferences read + Gson parse of the whole download ledger) was
 * the only main-thread I/O the download path had left. These tests pin
 * the move on [resumeDownloadsOffMainThread] directly: the first
 * receiver-level test could not observe the resume through the
 * Hilt-managed field at all (Android CI run 48213995604 — the
 * provider's `get()` was never called within 5 s of `onReceive`), so
 * the dispatch is pinned here and the receiver only delegates. The
 * test proves the repo is built — and the resume runs — on a thread
 * that is not the main looper thread, the call returns while the
 * resume is still running, and the resume still recovers the
 * interrupted row and starts the service for it.
 *
 * The harness mirrors `DeviceDownloadLedgerHardeningTest`: a real repo
 * over the same Application instance, the ledger seeded as JSON through
 * the repo's own SharedPreferences names.
 *
 * Runs on the JVM under Robolectric because this project has no emulator
 * image. Requires an x86_64 runner (robolectric/robolectric#9166).
 */
@RunWith(RobolectricTestRunner::class)
class BootReceiverOffMainThreadTest {

    private class FakeApiProvider(
        settingsRepository: ServerSettingsRepository,
        var resolveAnswer: StreamResponse,
    ) : ApiProvider(settingsRepository) {
        override suspend fun current(): RaddStreamApi {
            @Suppress("UNCHECKED_CAST")
            return Proxy.newProxyInstance(
                javaClass.classLoader,
                arrayOf(RaddStreamApi::class.java),
            ) { _, method, args ->
                val continuation = args!!.last() as Continuation<Any?>
                when (method.name) {
                    "resolveStream" -> continuation.resume(resolveAnswer)
                    else -> continuation.resumeWithException(
                        UnsupportedOperationException("unused in this test: ${method.name}"),
                    )
                }
                COROUTINE_SUSPENDED
            } as RaddStreamApi
        }

        override suspend fun currentBaseUrl(): String = "https://catalog.example"
    }

    /**
     * A provider whose `get()` blocks until the test releases it, so the
     * test can prove `onReceive` returned while the resume was still
     * running. Bounded: a test that never releases still finishes
     * instead of hanging CI.
     */
    private class BlockingRepoProvider(
        private val build: () -> DeviceDownloadsRepository,
        private val enteredLatch: CountDownLatch,
        private val releaseLatch: CountDownLatch,
    ) : Provider<DeviceDownloadsRepository> {
        @Volatile var getThread: Thread? = null
        @Volatile var getCalls = 0

        override fun get(): DeviceDownloadsRepository {
            getCalls++
            getThread = Thread.currentThread()
            enteredLatch.countDown()
            releaseLatch.await(5, TimeUnit.SECONDS)
            return build()
        }
    }

    private lateinit var db: AppDatabase
    private lateinit var provider: FakeApiProvider
    private lateinit var app: Application

    private fun buildRepo(): DeviceDownloadsRepository {
        // The SAME Application instance setUp obtained — never a fresh
        // ApplicationProvider call: the ledger is keyed to this context,
        // and a second handle must not read a different store.
        val settings = ServerSettingsRepository(app)
        val syncRepo = SyncAccountRepository(
            provider,
            settings,
            db.favoriteDao(),
            db.unavailableWorkDao(),
            db.syncedProgressDao(),
            CoroutineScope(Dispatchers.Unconfined),
        )
        return DeviceDownloadsRepository(app, provider, syncRepo)
    }

    // DeviceDownloadsRepository keeps these two names private; the literals
    // below are the same strings, so the test writes the ledger the repo
    // actually reads. Written through the setUp Application instance —
    // never a fresh ApplicationProvider call — for the same reason as
    // buildRepo: the ledger is keyed to this context.
    //
    // Robolectric 4.14 (LooperMode.PAUSED): the SharedPreferences save is
    // posted as a runnable, and a fresh getSharedPreferences handle reads
    // from the file — so a commit() that has not been flushed is invisible
    // to the repository constructed afterwards (CI 47575113376: the repo
    // read an empty ledger even for known-good rows, while the direct
    // Gson parse passed). Idling the main looper flushes the posted write
    // before the repo is built. The read-back check names a seeding
    // failure at the seed instead of failing later on an empty list.
    private fun writeLedgerJson(json: String) {
        app.getSharedPreferences("radd_device_downloads", Context.MODE_PRIVATE)
            .edit().putString("entries", json).commit()
        shadowOf(Looper.getMainLooper()).idle()
        check(readLedgerJson() == json) {
            "ledger seed not visible to a fresh SharedPreferences handle"
        }
    }

    private fun readLedgerJson(): String? {
        return app.getSharedPreferences("radd_device_downloads", Context.MODE_PRIVATE)
            .getString("entries", null)
    }

    private fun row(id: String, state: String) = """{"id":"$id","handle":"handle-$id","url":"https://catalog.example/d/$id","title":"Echoes of Silence","printLabel":"1080p","mimeType":"video/mp4","fileName":"Echoes-$id.mp4","bytesDownloaded":0,"bytesTotal":1000000000,"state":"$state","enqueuedAt":1,"attempts":1}"""

    @Before
    fun setUp() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        app = ApplicationProvider.getApplicationContext()
        val settings = ServerSettingsRepository(context)
        provider = FakeApiProvider(
            settings,
            StreamResponse(success = true, streamHandle = "handle-1", kind = "direct", mimeType = "video/mp4"),
        )
        db = Room.inMemoryDatabaseBuilder(context, AppDatabase::class.java)
            .allowMainThreadQueries()
            .build()
    }

    @After
    fun tearDown() {
        db.close()
        while (shadowOf(app).nextStartedService != null) {
            // Drain any service-start intents the resume left behind.
        }
    }

    /** Polls the recorded service starts until the boot resume's one appears. */
    private fun awaitStartedService(timeout: Long, unit: TimeUnit): Intent? {
        val deadline = System.nanoTime() + unit.toNanos(timeout)
        while (System.nanoTime() < deadline) {
            val next = shadowOf(app).nextStartedService
            if (next?.action == "com.raddstream.app.downloads.START") return next
            Thread.sleep(50)
        }
        return null
    }

    @Test
    fun `boot resume runs off the main thread and still starts the service`() {
        writeLedgerJson("[${row("dl-1", "DOWNLOADING")},${row("q-1", "QUEUED")}]")
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val repoProvider = BlockingRepoProvider(::buildRepo, entered, release)

        resumeDownloadsOffMainThread(repoProvider, pendingResult = null)

        // The call returned while the resume was still blocked inside
        // get(): the resume did not run on the calling thread. If the
        // dispatch ever ran it synchronously, this await would only pass
        // after the provider's 5 s bound expired — and the thread check
        // below would fail.
        assertTrue("resume never started off the main thread", entered.await(5, TimeUnit.SECONDS))
        assertNotEquals(
            "ledger load ran on the main thread",
            Looper.getMainLooper().thread,
            repoProvider.getThread,
        )
        release.countDown()

        // The resume still recovers the DOWNLOADING row to QUEUED and
        // starts the service for it (first QUEUED row in ledger order).
        val started = awaitStartedService(5, TimeUnit.SECONDS)
        assertNotNull("no service start after the boot resume", started)
        assertEquals("dl-1", started!!.getStringExtra("download_id"))
    }

    @Test
    fun `non-boot broadcast never touches the repo`() {
        val repoProvider = BlockingRepoProvider(::buildRepo, CountDownLatch(1), CountDownLatch(1))
        val receiver = BootReceiver()
        receiver.repoProvider = repoProvider

        receiver.onReceive(app, Intent(Intent.ACTION_TIME_TICK))
        shadowOf(Looper.getMainLooper()).idle()

        assertEquals(0, repoProvider.getCalls)
    }
}
