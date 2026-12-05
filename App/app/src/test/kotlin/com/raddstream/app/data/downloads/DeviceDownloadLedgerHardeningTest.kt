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
import com.raddstream.app.network.buildRaddGson
import com.raddstream.app.network.models.StreamResponse
import com.raddstream.app.sync.SyncAccountRepository
import java.lang.reflect.Proxy
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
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
 * 1-23 hardening (Dec 2026): the cold-start crash after a download-only
 * cycle. The review's top suspect is a poisoned download ledger — Gson
 * returns null for an unknown `state` string, and a null state crashes
 * `toUi()` (Kotlin's non-null check) during Hilt injection, before any
 * frame. These tests pin the fix at the ledger's edge: a row whose state
 * no build recognises must be dropped, never crash construction.
 *
 * Runs on the JVM under Robolectric because this project has no emulator
 * image. Requires an x86_64 runner (robolectric/robolectric#9166).
 */
@RunWith(RobolectricTestRunner::class)
class DeviceDownloadLedgerHardeningTest {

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
            // Drain any service-start intents the repo construction left behind.
        }
    }

    @Test
    fun `gson returns null for an unknown state string`() {
        // The premise the 1-23 fix stands on: an enum value no build
        // recognises (a state added by a future build, or a stale one)
        // deserialises to a null field, not an exception.
        val entries = buildRaddGson()
            .fromJson("[${row("poisoned-1", "COMPLETED")}]", Array<DeviceDownloadEntity>::class.java)
        assertEquals(1, entries.size)
        assertNull(entries[0].state)
    }

    @Test
    fun `an unknown state string in the ledger does not crash construction and the poisoned row is dropped`() {
        // "COMPLETED" is not a DeviceDownloadState — without the fix,
        // constructing the repository throws in toUi() during Hilt init.
        writeLedgerJson("[${row("good-1", "QUEUED")},${row("poisoned-1", "COMPLETED")}]")

        val repo = buildRepo()

        val visible = repo.downloads.value
        assertEquals(1, visible.size)
        assertEquals("good-1", visible[0].id)
        assertEquals(DeviceDownloadState.QUEUED, visible[0].state)
        assertNull(repo.entity("poisoned-1"))
        // The next persist writes the clean list back, so the poison does
        // not survive a restart: the stored JSON no longer names it.
        assertTrue(readLedgerJson()?.contains("COMPLETED") == false)
    }

    @Test
    fun `a ledger of only poisoned rows starts empty instead of crashing`() {
        writeLedgerJson("[${row("poisoned-1", "COMPLETED")},${row("poisoned-2", "BOGUS_STATE")}]")

        val repo = buildRepo()

        assertTrue(repo.downloads.value.isEmpty())
        assertNull(repo.entity("poisoned-1"))
        assertNull(repo.entity("poisoned-2"))
    }

    @Test
    fun `a fully corrupt ledger starts empty instead of crashing`() {
        writeLedgerJson("{not json at all")

        val repo = buildRepo()

        assertTrue(repo.downloads.value.isEmpty())
    }

    @Test
    fun `a ledger with only known states loads exactly as before`() {
        writeLedgerJson("[${row("good-1", "QUEUED")},${row("good-2", "PAUSED")}]")

        val repo = buildRepo()

        assertEquals(2, repo.downloads.value.size)
        assertEquals(DeviceDownloadState.QUEUED, repo.entity("good-1")!!.state)
        assertEquals(DeviceDownloadState.PAUSED, repo.entity("good-2")!!.state)
    }
}
