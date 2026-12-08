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
 * Lane 3 (7 Dec 2026): the resume-time resumable switch. The 2820 device
 * proof restarted every resume from near zero (623 MB → 40 MB, 1.1 GB →
 * 23 MB) because the switch only ran on a segmented fallback, and a
 * resume with bytes and no journal never runs one — so the switch was
 * dead code for exactly the resume case it was built for. The service
 * now asks [DeviceDownloadsRepository.switchIfCurrentNotResumable] when
 * no fallback ran: it resolves the current copy once and switches only
 * when that copy is proven non-resumable.
 *
 * Runs on the JVM under Robolectric because this project has no emulator
 * image. Requires an x86_64 runner (robolectric/robolectric#9166).
 */
@RunWith(RobolectricTestRunner::class)
class DownloadResumeSwitchTest {

    private class FakeApiProvider(
        settingsRepository: ServerSettingsRepository,
        var answers: Map<String, StreamResponse>,
    ) : ApiProvider(settingsRepository) {
        /** Every handle resolveStream was asked about, in order. */
        val resolveCalls = mutableListOf<String>()

        override suspend fun current(): RaddStreamApi {
            @Suppress("UNCHECKED_CAST")
            return Proxy.newProxyInstance(
                javaClass.classLoader,
                arrayOf(RaddStreamApi::class.java),
            ) { _, method, args ->
                val continuation = args!!.last() as Continuation<Any?>
                when (method.name) {
                    "resolveStream" -> {
                        val handle = args[0] as String
                        resolveCalls += handle
                        continuation.resume(
                            answers[handle] ?: StreamResponse(success = false),
                        )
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

    private fun fileMeta(
        handle: String,
        resumable: Boolean,
        size: Long = 890_890_071L,
        resolvedStreamId: String? = null,
        resolvedQuality: String? = null,
    ) =
        StreamResponse(
            success = true,
            streamHandle = handle,
            kind = "url",
            mimeType = "video/x-matroska",
            fileSizeBytes = size,
            resumable = resumable,
            resolvedStreamId = resolvedStreamId,
            resolvedQuality = resolvedQuality,
        )

    @Before
    fun setUp() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        app = ApplicationProvider.getApplicationContext()
        val externalDir = app.getExternalFilesDir(null)?.apply { mkdirs() }
        if (externalDir != null) {
            val bs = ShadowStatFs.BLOCK_SIZE
            val blocks = (4L * 1024 * 1024 * 1024 / bs).toInt()
            ShadowStatFs.registerStats(externalDir.absolutePath, blocks, blocks, blocks)
        }
        val settings = ServerSettingsRepository(context)
        provider = FakeApiProvider(settings, emptyMap())
        db = Room.inMemoryDatabaseBuilder(context, AppDatabase::class.java)
            .allowMainThreadQueries()
            .build()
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
        while (shadowOf(app).nextStartedService != null) {
            // Drain any service-start intents the repo construction left behind.
        }
    }

    /** Seed one PAUSED entry with bytes on disk, through the real enqueue path. */
    private fun seedPaused(
        handle: String,
        backups: List<String>,
        bytesDownloaded: Long = 623_000_000L,
        band: String? = null,
    ): String = runBlocking {
        val result = repo.enqueue(handle, "Toy Story 5", "720p", backupHandles = backups, band = band)
        assertTrue(result is DeviceDownloadResult.Enqueued)
        val id = (result as DeviceDownloadResult.Enqueued).download.id
        // The enqueue's own resolve is not part of the switch's count.
        provider.resolveCalls.clear()
        repo.markPaused(id, bytesDownloaded, DeviceDownloadPauseKind.USER)
        id
    }

    @Test
    fun `a resumable current copy stands and the switch never runs`() = runBlocking {
        provider.answers = mapOf("primary" to fileMeta("primary", resumable = true))
        val id = seedPaused("primary", listOf("b1", "b2"))

        assertFalse(repo.switchIfCurrentNotResumable(id))

        assertEquals("primary", repo.entity(id)!!.handle)
        // Only the trigger resolve ran — no backup was ever asked about.
        assertEquals(listOf("primary"), provider.resolveCalls)
    }

    @Test
    fun `a non-resumable current copy switches to the first resumable backup`() = runBlocking {
        provider.answers = mapOf(
            "primary" to fileMeta("primary", resumable = false, size = 1_076_554_689L),
            "b1" to fileMeta("b1", resumable = false),
            "b2" to fileMeta("b2", resumable = true),
        )
        val id = seedPaused("primary", listOf("b1", "b2"))

        assertTrue(repo.switchIfCurrentNotResumable(id))

        val after = repo.entity(id)!!
        assertEquals("b2", after.handle)
        assertEquals(DeviceDownloadState.QUEUED, after.state)
        assertEquals(0L, after.bytesDownloaded)
        // The untried backups ride along, then the old copy last.
        assertEquals(listOf("primary"), after.backupHandles)
        assertEquals(890_890_071L, after.bytesTotal)
    }

    @Test
    fun `an unresolvable current copy is left alone`() = runBlocking {
        // The seed needs the primary to resolve (enqueue verifies it),
        // so resolve it for the seed and take it away before the switch:
        // the switch then faces the unresolvable copy a dead link leaves.
        provider.answers = mapOf(
            "primary" to fileMeta("primary", resumable = false),
            "b1" to fileMeta("b1", resumable = true),
        )
        val id = seedPaused("primary", listOf("b1"))
        provider.answers = mapOf("b1" to fileMeta("b1", resumable = true))

        assertFalse(repo.switchIfCurrentNotResumable(id))

        assertEquals("primary", repo.entity(id)!!.handle)
        assertEquals(listOf("primary"), provider.resolveCalls)
    }

    @Test
    fun `the switch only tries the first ten backups`() = runBlocking {
        val backups = (0..11).map { "b$it" }
        provider.answers = backups.associateWith { handle ->
            // Only the 11th backup (index 10) resumes — past the bound.
            fileMeta(handle, resumable = handle == "b10")
        } + mapOf("primary" to fileMeta("primary", resumable = false))
        val id = seedPaused("primary", backups)

        assertFalse(repo.switchToResumableBackup(id))

        assertEquals("primary", repo.entity(id)!!.handle)
        assertEquals(backups.take(10), provider.resolveCalls)
    }

    @Test
    fun `a row with no backups never resolves anything`() = runBlocking {
        provider.answers = mapOf("primary" to fileMeta("primary", resumable = false))
        val id = seedPaused("primary", emptyList())

        assertFalse(repo.switchIfCurrentNotResumable(id))

        assertTrue(provider.resolveCalls.isEmpty())
        assertEquals("primary", repo.entity(id)!!.handle)
    }

    // Defect C (8 Dec 2026): the resume-switch is band-aware, not strict.
    // A backup whose resolve substitutes a same-quality copy is the
    // resume-switch the viewer asked for; one that substitutes a
    // different quality is skipped; a row with no stored band (enqueued
    // before the field existed) keeps the strict rule.

    @Test
    fun `the stored band survives the enqueue`() = runBlocking {
        provider.answers = mapOf("primary" to fileMeta("primary", resumable = true))
        val id = seedPaused("primary", listOf("b1"), band = "720p")

        assertEquals("720p", repo.entity(id)!!.band)
    }

    @Test
    fun `a same-quality substitution is switched to`() = runBlocking {
        provider.answers = mapOf(
            "primary" to fileMeta("primary", resumable = false),
            // The backup's resolve names a different file at the same
            // quality — the server's own substitution for a dead copy.
            "b1" to fileMeta("b1", resumable = true, resolvedStreamId = "b1-sub", resolvedQuality = "720p"),
        )
        val id = seedPaused("primary", listOf("b1"), band = "720p")

        assertTrue(repo.switchIfCurrentNotResumable(id))

        assertEquals("b1", repo.entity(id)!!.handle)
    }

    @Test
    fun `a different-quality substitution is skipped`() = runBlocking {
        provider.answers = mapOf(
            "primary" to fileMeta("primary", resumable = false),
            // The backup's resolve substitutes a 1080p copy for a 720p
            // row — a quality change, not a same-quality switch.
            "b1" to fileMeta("b1", resumable = true, resolvedStreamId = "b1-sub", resolvedQuality = "1080p"),
            "b2" to fileMeta("b2", resumable = true),
        )
        val id = seedPaused("primary", listOf("b1", "b2"), band = "720p")

        assertTrue(repo.switchIfCurrentNotResumable(id))

        assertEquals("b2", repo.entity(id)!!.handle)
    }

    @Test
    fun `a row with no stored band refuses any substitution`() = runBlocking {
        provider.answers = mapOf(
            "primary" to fileMeta("primary", resumable = false),
            "b1" to fileMeta("b1", resumable = true, resolvedStreamId = "b1-sub", resolvedQuality = "720p"),
        )
        val id = seedPaused("primary", listOf("b1"))

        assertFalse(repo.switchIfCurrentNotResumable(id))

        assertEquals("primary", repo.entity(id)!!.handle)
    }
}
