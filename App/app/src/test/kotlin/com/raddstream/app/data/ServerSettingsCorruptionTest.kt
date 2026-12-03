package com.raddstream.app.data

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import java.io.File
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * 1-22 (Dec 2026): build 2661 crashed on EVERY launch after the first
 * local-file playback — splash, then "Radd keeps stopping" — even after a
 * cache clear + force stop. The diagnosis: a torn `radd_stream_settings`
 * DataStore file (a hard kill at player exit, plausibly mid-write) read by
 * three LaunchedEffect collects in MainActivity with no `.catch` and no
 * corruption handler on the store. These tests pin the durable fix: a
 * corrupt settings file resets to the fresh-install defaults instead of
 * throwing, for all three flows MainActivity reads at launch.
 *
 * The logcat was never captured (Revyl's web UI has no terminal/adb), so
 * this pins the investigator's hypothesis — which fits every observed
 * fact — not a log-confirmed stack.
 *
 * Each test corrupts the file BEFORE creating any repository, so the
 * first DataStore read in the class hits the garbage and the handler
 * replaces the file with valid empty preferences. After that read the
 * store is a working empty store, so the later tests read the same
 * defaults from the recovered state.
 *
 * No test in this class ever SAVES. The DataStore behind the repository
 * is a process-wide singleton (the `preferencesDataStore` delegate
 * caches one instance), so a save in one test would poison the
 * defaults assertions of the others — a recovery test that saved
 * consent=true failed exactly this way on its first CI run (the consent
 * test then read the cached `true` instead of null). Recovery is
 * proven save-free instead: a second read after the corrupt read still
 * returns the default, which only a working, replaced store can do.
 */
@RunWith(RobolectricTestRunner::class)
class ServerSettingsCorruptionTest {

    /** The DataStore file the repository reads, under Robolectric. */
    private fun settingsFile(context: Context): File =
        File(context.filesDir, "datastore/radd_stream_settings.preferences_pb")

    /**
     * Overwrite the settings file with bytes no protobuf parser can read:
     * 0xFF is a tag with wire type 7 (only 0–5 exist), and a run of them is
     * a malformed varint besides — the parse fails on the first byte.
     */
    private fun corruptSettingsFile(context: Context) {
        val file = settingsFile(context)
        file.parentFile?.mkdirs()
        file.writeBytes(ByteArray(64) { 0xFF.toByte() })
    }

    private fun settings(): ServerSettingsRepository {
        val context = ApplicationProvider.getApplicationContext<Context>()
        return ServerSettingsRepository(context)
    }

    @Test
    fun `a corrupt settings file reads as never-seen disclaimer`() = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        corruptSettingsFile(context)

        assertEquals(-1, settings().disclaimerSeenVersion.first())
    }

    @Test
    fun `a corrupt settings file reads as never-asked analytics consent`() = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        corruptSettingsFile(context)

        assertNull(settings().analyticsConsent.first())
    }

    @Test
    fun `a corrupt settings file reads as never-skipped analytics dialog`() = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        corruptSettingsFile(context)

        assertNull(settings().analyticsConsentSkippedAt.first())
    }

    @Test
    fun `a corrupt settings file is replaced, so the store keeps answering`() = runBlocking {
        val context = ApplicationProvider.getApplicationContext<Context>()
        corruptSettingsFile(context)
        val settings = settings()

        // The corrupt read resets to defaults, not a throw.
        assertEquals(-1, settings.disclaimerSeenVersion.first())
        // And a second read still answers: the file the handler wrote is
        // a valid empty store, not a tombstone — the store is usable
        // afterwards, it is not wedged in its error state.
        assertEquals(-1, settings.disclaimerSeenVersion.first())
        assertNull(settings.analyticsConsent.first())
    }
}
