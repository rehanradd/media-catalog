package com.raddstream.app.data.downloads

import android.app.Application
import android.content.Context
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
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import kotlin.coroutines.Continuation
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED

/**
 * 9 Dec 2026 (unknown-size completion, G6): a download that ends
 * cleanly with no declared total must reach READY — and its final
 * size is the actual bytes downloaded, not the 0 the row carried
 * while it ran (the AirFlix shape: indeterminate progress + final
 * size = actual bytes). A download WITH a size still lands with
 * that size, exactly as before.
 *
 * Runs on the JVM under Robolectric because this project has no emulator
 * image. Requires an x86_64 runner (robolectric/robolectric#9166).
 * Harness copied from DeviceDownloadLedgerHardeningTest — same ledger
 * seeding (commit + idle the main looper so the repo reads it).
 */
@RunWith(RobolectricTestRunner::class)
class DownloadUnknownSizeCompletionTest {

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

    private lateinit var db: AppDatabase
    private lateinit var provider: FakeApiProvider
    private lateinit var app: Application

    private fun buildRepo(): DeviceDownloadsRepository {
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

    private fun writeLedgerJson(json: String) {
        app.getSharedPreferences("radd_device_downloads", Context.MODE_PRIVATE)
            .edit().putString("entries", json).commit()
        shadowOf(Looper.getMainLooper()).idle()
        check(
            app.getSharedPreferences("radd_device_downloads", Context.MODE_PRIVATE)
                .getString("entries", null) == json,
        ) { "ledger seed not visible to a fresh SharedPreferences handle" }
    }

    private fun row(id: String, bytesDownloaded: Long, bytesTotal: Long, state: String) =
        """{"id":"$id","handle":"handle-$id","url":"https://catalog.example/d/$id","title":"Echoes of Silence","printLabel":"1080p","mimeType":"video/mp4","fileName":"Echoes-$id.mp4","bytesDownloaded":$bytesDownloaded,"bytesTotal":$bytesTotal,"state":"$state","enqueuedAt":1,"attempts":1}"""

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
    }

    @Test
    fun `a total-less download that ends cleanly reaches READY with final size equal to the actual bytes`() {
        writeLedgerJson("[${row("d1", 450_000_000L, 0L, "DOWNLOADING")}]")

        val repo = buildRepo()
        repo.markReady("d1", 450_000_000L, 0L, "content://media/external/video/media/123")

        val landed = repo.entity("d1")!!
        assertEquals(DeviceDownloadState.READY, landed.state)
        assertEquals(450_000_000L, landed.bytesDownloaded)
        // The final size is the actual bytes — not the 0 the row ran with.
        assertEquals(450_000_000L, landed.bytesTotal)
    }

    @Test
    fun `a download WITH a size still lands with that size`() {
        writeLedgerJson("[${row("d1", 1_000_000_000L, 1_000_000_000L, "DOWNLOADING")}]")

        val repo = buildRepo()
        repo.markReady("d1", 1_000_000_000L, 1_000_000_000L, "content://media/external/video/media/123")

        val landed = repo.entity("d1")!!
        assertEquals(DeviceDownloadState.READY, landed.state)
        assertEquals(1_000_000_000L, landed.bytesTotal)
    }
}
