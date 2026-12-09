package com.raddstream.app.data

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.core.handlers.ReplaceFileCorruptionHandler
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.raddstream.app.viewmodel.RememberedPrint
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.flow.first

// Multimovies UI/UX top-10 #6 (Dec 2026): the remembered server, in this
// app's terms — the print that actually played, per work, so the next
// visit pre-resolves and plays the copy that already proved itself instead
// of re-ranking from scratch. Same guard as the local-resume store: a torn
// file resets to "nothing remembered" instead of throwing. The key is the
// work ref's hash, never the ref itself (it can carry a site slug); the
// value is one string, "<releaseId>|<streamId>|<band>|<updatedAtMs>".
private val Context.preferredPrintDataStore by preferencesDataStore(
    name = "preferred_prints",
    corruptionHandler = ReplaceFileCorruptionHandler { emptyPreferences() },
)

/** How many works keep a remembered print before the oldest ones are pruned. */
const val MAX_PREFERRED_PRINTS = 100

/** A remembered print is keyed by the work ref's hash, never by the ref itself. */
fun preferredPrintKey(workRef: String): String = "preferred_print_" + sha256Hex(workRef)

/** A stored remembered print: "<releaseId>|<streamId>|<band>|<updatedAtMs>". */
fun formatRememberedPrint(print: RememberedPrint, updatedAtMs: Long): String =
    "${print.releaseId}|${print.streamId}|${print.band}|$updatedAtMs"

/** The stored remembered print, or null when the value is missing or malformed. */
fun parseRememberedPrint(value: String?): RememberedPrint? {
    if (value.isNullOrBlank()) return null
    val parts = value.split('|')
    if (parts.size < 4) return null
    val releaseId = parts[0].toIntOrNull() ?: return null
    val streamId = parts[1].takeIf { it.isNotBlank() } ?: return null
    return RememberedPrint(releaseId = releaseId, streamId = streamId, band = parts[2])
}

/** The stored write time, or null when the value is missing or malformed. */
fun parseRememberedPrintUpdatedAt(value: String?): Long? =
    value?.split('|')?.getOrNull(3)?.toLongOrNull()

/**
 * Which stored entries to drop so only the [keep] newest (by write time)
 * survive. Entries with no readable write time count as the oldest. Pure, so
 * the pruning rule is pinned by a JVM test.
 */
fun preferredPrintKeysToPrune(entries: Map<String, String>, keep: Int = MAX_PREFERRED_PRINTS): Set<String> {
    if (entries.size <= keep) return emptySet()
    return entries.entries
        .sortedBy { parseRememberedPrintUpdatedAt(it.value) ?: 0L }
        .take(entries.size - keep)
        .map { it.key }
        .toSet()
}

/**
 * The print that actually played for each work, so the next visit starts
 * where the last one proved itself. The write rule: only a real play
 * records — the ViewModel calls [rememberPrint] when a Play actually
 * launches (bundle, local file, or fallback link), never for a print that
 * was merely pre-resolved. A print that later fails to play is overwritten
 * by the next successful one, so a stale memory never outlives one good
 * play. The read is one lookup at detail load; a miss means "rank fresh",
 * never an error.
 */
@Singleton
class PreferredPrintStore @Inject constructor(
    @ApplicationContext context: Context,
) {
    private val dataStore: DataStore<Preferences> = context.preferredPrintDataStore

    suspend fun rememberedPrintFor(workRef: String): RememberedPrint? {
        if (workRef.isBlank()) return null
        val preferences = dataStore.data.first()
        return parseRememberedPrint(preferences[stringPreferencesKey(preferredPrintKey(workRef))])
    }

    suspend fun rememberPrint(workRef: String, print: RememberedPrint) {
        if (workRef.isBlank()) return
        dataStore.edit { preferences ->
            val key = stringPreferencesKey(preferredPrintKey(workRef))
            preferences[key] = formatRememberedPrint(print, System.currentTimeMillis())
            // asMap() keys are Key<*>: name them before pruning, which is keyed by name.
            val stored = preferences.asMap()
                .filterKeys { it.name.startsWith("preferred_print_") }
                .entries
                .associate { it.key.name to (it.value as? String).orEmpty() }
            for (stale in preferredPrintKeysToPrune(stored)) {
                preferences.remove(stringPreferencesKey(stale))
            }
        }
    }

    suspend fun forgetPrint(workRef: String) {
        if (workRef.isBlank()) return
        dataStore.edit { preferences ->
            preferences.remove(stringPreferencesKey(preferredPrintKey(workRef)))
        }
    }
}
