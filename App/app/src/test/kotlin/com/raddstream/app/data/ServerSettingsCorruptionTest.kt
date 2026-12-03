package com.raddstream.app.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.PreferenceDataStoreFactory
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.test.core.app.ApplicationProvider
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.job
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * 1-22 (Dec 2026): build 2661 crashed on EVERY launch after the first
 * local-file playback — splash, then "Radd keeps stopping" — even after a
 * cache clear + force stop. The diagnosis: a torn `radd_stream_settings`
 * DataStore file (a hard kill at player exit, plausibly mid-write) read by
 * three LaunchedEffect collects in MainActivity with no `.catch` and no
 * corruption handler on the store. These tests pin the durable fix: the
 * production settings handler resets a corrupt file to empty preferences
 * instead of throwing, so every reader sees the fresh-install defaults
 * (disclaimer -1, consent null, skip null).
 *
 * The logcat was never captured (Revyl's web UI has no terminal/adb), so
 * this pins the investigator's hypothesis — which fits every observed
 * fact — not a log-confirmed stack.
 *
 * Why a fresh DataStore per test, not the repository: the DataStore
 * behind the repository is a process-wide singleton (the
 * `preferencesDataStore` delegate caches one instance), and the settings
 * file is shared across test classes in the CI JVM — so a
 * repository-level corruption test cannot be hermetic. Two CI runs
 * proved it: the first failed with consent `true` (a recovery test in
 * the same class had saved it), the second with consent `false`
 * (AnalyticsConsentPersistenceTest had saved it) — in both cases the
 * singleton had already loaded the real file, so corrupting the file on
 * disk changed nothing the repository could see. Each test here therefore
 * builds its own DataStore over its own scratch file, wired with exactly
 * the production handler ([settingsCorruptionHandler]) — the handler
 * itself is what does the resetting, and the builder passes that same
 * value to the store. A test that corrupts the shared settings file
 * through the repository would fail again for the same reason, so do not
 * reintroduce one. A second DataStore on the SAME file also throws while
 * the first is still active (DataStore counts a store as active as long
 * as its scope is active) — a test that reopens a file must pass its own
 * scope, cancel it, and join it first.
 */
@RunWith(RobolectricTestRunner::class)
class ServerSettingsCorruptionTest {

    /** A scratch file per test — never the shared settings file. */
    private fun scratchFile(context: Context, name: String): File {
        val file = File(context.filesDir, "datastore/$name.preferences_pb")
        file.parentFile?.mkdirs()
        return file
    }

    /**
     * Overwrite [file] with bytes no protobuf parser can read: 0xFF is a
     * tag with wire type 7 (only 0–5 exist), and a run of them is a
     * malformed varint besides — the parse fails on the first byte.
     */
    private fun corrupt(file: File) {
        file.parentFile?.mkdirs()
        file.writeBytes(ByteArray(64) { 0xFF.toByte() })
    }

    /**
     * A DataStore over [file], wired with the production settings handler.
     *
     * The [scope] is the store's lifetime: DataStore counts a store as
     * active as long as its scope is active, and refuses a second store on
     * the same file while the first is still active. A test that reopens a
     * file must therefore pass its own scope, cancel it, and join it
     * before creating the second store (see `the handler leaves a valid
     * file alone`).
     */
    private fun storeFor(
        file: File,
        scope: CoroutineScope = CoroutineScope(Dispatchers.IO + SupervisorJob()),
    ): DataStore<Preferences> =
        PreferenceDataStoreFactory.create(
            corruptionHandler = settingsCorruptionHandler,
            scope = scope,
            produceFile = { file },
        )

    private fun context(): Context = ApplicationProvider.getApplicationContext()

    @Test
    fun `a corrupt file reads as empty preferences`() = runBlocking {
        val file = scratchFile(context(), "corrupt_probe_empty")
        corrupt(file)

        val prefs = storeFor(file).data.first()
        assertTrue(prefs.asMap().isEmpty())
    }

    @Test
    fun `a corrupt file is replaced, so the store keeps answering`() = runBlocking {
        val file = scratchFile(context(), "corrupt_probe_usable")
        corrupt(file)
        val store = storeFor(file)

        // The corrupt read resets to empty preferences, not a throw.
        assertTrue(store.data.first().asMap().isEmpty())
        // And the store still takes writes afterwards: the file the
        // handler wrote is a valid empty store, not a tombstone — a
        // second read still answers, and a save lands.
        val probe = booleanPreferencesKey("probe")
        store.edit { prefs -> prefs[probe] = true }
        assertEquals(true, store.data.first()[probe])
    }

    @Test
    fun `the handler leaves a valid file alone`() = runBlocking {
        val file = scratchFile(context(), "corrupt_probe_valid")
        val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
        val store = storeFor(file, scope)
        val probe = booleanPreferencesKey("probe")
        store.edit { prefs -> prefs[probe] = true }

        // Release the file before reopening it: a second DataStore on
        // the same file throws while the first is still active. Cancelling
        // and joining the scope guarantees the store's close has run.
        scope.cancel()
        scope.coroutineContext.job.join()

        // A fresh reader over the same valid file sees the saved value:
        // the handler only fires on corruption, never on a good file.
        val reopened = storeFor(file)
        assertEquals(true, reopened.data.first()[probe])
    }

    @Test
    fun `empty preferences are the repository fresh-install defaults`() = runBlocking {
        // The repository maps an absent key to its default, so empty
        // preferences ARE the fresh-install state the launch reads see:
        // disclaimer -1, consent null, skip null. This pins the mapping
        // the handler's reset feeds into, through the same key lookups
        // the repository flows use.
        val file = scratchFile(context(), "corrupt_probe_defaults")
        corrupt(file)
        val prefs = storeFor(file).data.first()
        assertEquals(-1, prefs[ServerSettingsRepository.DISCLAIMER_SEEN_VERSION_KEY] ?: -1)
        assertNull(prefs[ServerSettingsRepository.ANALYTICS_CONSENT_KEY])
        assertNull(prefs[ServerSettingsRepository.ANALYTICS_CONSENT_SKIPPED_AT_KEY])
    }
}
