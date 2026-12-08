package com.raddstream.app.data.probe

import android.content.Context
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.intPreferencesKey
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.google.gson.Gson
import com.google.gson.reflect.TypeToken
import com.raddstream.app.data.settingsCorruptionHandler
import com.raddstream.app.network.models.ProbeReportResult
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

private val Context.probeStateDataStore by preferencesDataStore(
    name = "device_probe_state",
    corruptionHandler = settingsCorruptionHandler,
)

/**
 * The prober's local state, behind an interface so the coordinator's
 * batching is unit-testable without DataStore: pending results, the
 * last assignment / batch instants, the 429 back-off, and the daily
 * count. One small DataStore file, following the app's existing
 * settings pattern (no Room table: at most a few hundred small rows,
 * and a torn file resets to "nothing pending" instead of killing the
 * app — the results are re-probeable, the server re-assigns them).
 *
 * Pending results older than [PENDING_MAX_AGE_MS] are pruned on read:
 * a lease lives 900 s, so a result older than an hour names a lease the
 * server has already reclaimed, and reporting it would only buy a
 * `not_assigned` drop.
 */
interface ProbeState {
    suspend fun pendingResults(nowMs: Long): List<ProbeReportResult>
    suspend fun addPending(results: List<ProbeReportResult>, nowMs: Long)
    suspend fun removeReported(reported: List<ProbeReportResult>)
    suspend fun lastAssignAtMs(): Long
    suspend fun setLastAssignAtMs(nowMs: Long)
    suspend fun lastBatchAtMs(): Long
    suspend fun reportBlockedUntilMs(): Long
    suspend fun setReportBlockedUntilMs(untilMs: Long)
    suspend fun sentToday(nowMs: Long): Int
    suspend fun recordBatchSent(count: Int, nowMs: Long)
}

@Singleton
class ProbeStore @Inject constructor(
    @ApplicationContext private val context: Context,
) : ProbeState {
    private val dataStore get() = context.probeStateDataStore
    private val gson = Gson()

    override suspend fun pendingResults(nowMs: Long): List<ProbeReportResult> {
        val stored = readPendingRaw()
        val fresh = stored.filter { it.checkedAt * 1000 > nowMs - PENDING_MAX_AGE_MS }
        if (fresh.size != stored.size) {
            writePendingRaw(fresh)
        }
        return fresh
    }

    override suspend fun addPending(results: List<ProbeReportResult>, nowMs: Long) {
        if (results.isEmpty()) return
        val current = readPendingRaw()
            .filter { it.checkedAt * 1000 > nowMs - PENDING_MAX_AGE_MS }
        val merged = (current + results)
            // A re-probe of the same handle replaces the stale sample.
            .groupBy { it.streamId }
            .values.map { it.maxByOrNull { sample -> sample.checkedAt }!! }
            // Oldest first, capped: the batch sends the head of the queue.
            .sortedBy { it.checkedAt }
            .takeLast(MAX_PENDING_STORED)
        writePendingRaw(merged)
    }

    override suspend fun removeReported(reported: List<ProbeReportResult>) {
        if (reported.isEmpty()) return
        val keys = reported.map { it.streamId to it.checkedAt }.toSet()
        val remaining = readPendingRaw().filter { (it.streamId to it.checkedAt) !in keys }
        writePendingRaw(remaining)
    }

    override suspend fun lastAssignAtMs(): Long =
        dataStore.data.map { it[LAST_ASSIGN_AT_MS_KEY] ?: 0L }.first()

    override suspend fun setLastAssignAtMs(nowMs: Long) {
        dataStore.edit { it[LAST_ASSIGN_AT_MS_KEY] = nowMs }
    }

    override suspend fun lastBatchAtMs(): Long =
        dataStore.data.map { it[LAST_BATCH_AT_MS_KEY] ?: 0L }.first()

    override suspend fun reportBlockedUntilMs(): Long =
        dataStore.data.map { it[REPORT_BLOCKED_UNTIL_MS_KEY] ?: 0L }.first()

    override suspend fun setReportBlockedUntilMs(untilMs: Long) {
        dataStore.edit { it[REPORT_BLOCKED_UNTIL_MS_KEY] = untilMs }
    }

    override suspend fun sentToday(nowMs: Long): Int {
        val day = utcDayStartMs(nowMs)
        val prefs = dataStore.data.first()
        if ((prefs[SENT_TODAY_DAY_KEY] ?: 0L) != day) return 0
        return prefs[SENT_TODAY_COUNT_KEY] ?: 0
    }

    override suspend fun recordBatchSent(count: Int, nowMs: Long) {
        val day = utcDayStartMs(nowMs)
        dataStore.edit { prefs ->
            val today = if ((prefs[SENT_TODAY_DAY_KEY] ?: 0L) == day) {
                prefs[SENT_TODAY_COUNT_KEY] ?: 0
            } else {
                0
            }
            prefs[SENT_TODAY_DAY_KEY] = day
            prefs[SENT_TODAY_COUNT_KEY] = today + count
            prefs[LAST_BATCH_AT_MS_KEY] = nowMs
        }
    }

    private suspend fun readPendingRaw(): List<ProbeReportResult> {
        val json = dataStore.data.map { it[PENDING_JSON_KEY] }.first() ?: return emptyList()
        return runCatching {
            gson.fromJson<List<ProbeReportResult>>(json, pendingListType)
        }.getOrNull() ?: emptyList()
    }

    private suspend fun writePendingRaw(results: List<ProbeReportResult>) {
        val json = gson.toJson(results)
        dataStore.edit { it[PENDING_JSON_KEY] = json }
    }

    companion object {
        /** One batch / 5 minutes, server-enforced (design §2). */
        const val MIN_BATCH_INTERVAL_MS: Long = 5L * 60 * 1000

        /** Max results in one report call (server ceiling, design §2). */
        const val MAX_RESULTS_PER_BATCH: Int = 100

        /** Results older than this name a dead lease and are pruned, never sent. */
        const val PENDING_MAX_AGE_MS: Long = 60L * 60 * 1000

        /** Stored-pending cap: at most five batches' worth of backlog. */
        const val MAX_PENDING_STORED: Int = 500

        private val PENDING_JSON_KEY = stringPreferencesKey("probe_pending_json")
        private val LAST_ASSIGN_AT_MS_KEY = longPreferencesKey("probe_last_assign_at_ms")
        private val LAST_BATCH_AT_MS_KEY = longPreferencesKey("probe_last_batch_at_ms")
        private val REPORT_BLOCKED_UNTIL_MS_KEY = longPreferencesKey("probe_report_blocked_until_ms")
        private val SENT_TODAY_DAY_KEY = longPreferencesKey("probe_sent_today_day_ms")
        private val SENT_TODAY_COUNT_KEY = intPreferencesKey("probe_sent_today_count")

        private val pendingListType =
            object : TypeToken<List<ProbeReportResult>>() {}.type

        /** UTC day start in epoch ms — the server counts the daily cap per UTC day. */
        internal fun utcDayStartMs(nowMs: Long): Long = nowMs - (nowMs % 86_400_000L)
    }
}
