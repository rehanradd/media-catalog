package com.raddstream.app.data.probe

import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.models.ProbeAssignResponse
import com.raddstream.app.network.models.ProbeReportRequest
import com.raddstream.app.network.models.ProbeReportResponse
import java.text.SimpleDateFormat
import java.util.Locale
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import retrofit2.HttpException

/**
 * The device prober's orchestration (design §§1, 2, 5, 10): one run asks
 * the server for a leased batch, probes ONLY those handles, banks the
 * results locally, and reports them as ONE batch call.
 *
 * The hard rules live here, not in the caller:
 *
 * - Assignment-only: a link the server did not assign is never probed
 *   and never reported. The server re-checks the lease on every result
 *   and drops anything unassigned, so a stale local queue cannot leak
 *   work the server never handed out.
 * - Batched reporting (owner hard rule, 01:55 PKT 8 Dec): results
 *   accumulate in [ProbeState] and leave in one `POST
 *   /api/v2/probes/report` — at most 100 results, at most 1 batch / 5
 *   min, at most `probe_daily_cap` results / day. Never one call per
 *   check, never one call per second.
 * - A 429 + `Retry-After` is OBEYED: the pending results stay stored,
 *   the back-off instant is recorded, and no report is attempted again
 *   until it passes. No immediate retry, ever.
 * - Yield: probing stops between probes the moment playback or a
 *   download starts, and never starts while either is active.
 * - No Wi-Fi / charging filter (owner order 01:45 PKT 8 Dec): the only
 *   pauses are no internet and Battery Saver. The frequency key is the
 *   coverage cadence, not a connectivity gate.
 *
 * Every failure is a quiet no-op that the next session or worker run
 * retries: a probe batch that never arrives is still true tomorrow,
 * and a report that fails stays queued instead of being lost.
 */
sealed class ProbeRunResult {
    /** The operator kill switch, the user toggle, or a daily cap of 0. */
    data object Disabled : ProbeRunResult()
    data object NoInternet : ProbeRunResult()
    data object BatterySaver : ProbeRunResult()
    /** Playback or a download is active — yield, try again next session. */
    data object Busy : ProbeRunResult()
    data object RateLimited : ProbeRunResult()
    data object NoServer : ProbeRunResult()
    data object AssignFailed : ProbeRunResult()
    data object ServerDisabled : ProbeRunResult()
    /** Nothing assigned and nothing pending to flush. */
    data object NoWork : ProbeRunResult()
    data object DailyCap : ProbeRunResult()
    /** A batch went out less than 5 minutes ago; the pending results wait. */
    data object TooSoon : ProbeRunResult()
    data object ReportFailed : ProbeRunResult()
    /** One batch call carried [count] results to the server. */
    data class Reported(val count: Int) : ProbeRunResult()
}

/** The two probe calls, behind an interface so tests can record them. */
interface ProbeApiGateway {
    suspend fun baseUrl(): String
    suspend fun assign(deviceToken: String, limit: Int): ProbeAssignResponse
    suspend fun report(deviceToken: String, body: ProbeReportRequest): ProbeReportResponse
}

@Singleton
class RetrofitProbeApiGateway @Inject constructor(
    private val apiProvider: ApiProvider,
) : ProbeApiGateway {
    override suspend fun baseUrl(): String = apiProvider.currentBaseUrl()

    override suspend fun assign(deviceToken: String, limit: Int): ProbeAssignResponse =
        apiProvider.current().getProbeAssignments(deviceToken, limit)

    override suspend fun report(deviceToken: String, body: ProbeReportRequest): ProbeReportResponse =
        apiProvider.current().reportProbeResults(deviceToken, body)
}

/** The prober inputs the coordinator reads, behind an interface so tests can fake them. */
interface ProbeSettingsSource {
    val probeConfig: Flow<ProbeConfig>
    val probeUserEnabled: Flow<Boolean>
}

/** The per-install token, behind an interface so tests can fake it. */
interface ProbeTokenSource {
    suspend fun getOrCreate(): String
}

@Singleton
class ProbeCoordinator @Inject constructor(
    private val settings: ProbeSettingsSource,
    private val tokenStore: ProbeTokenSource,
    private val state: ProbeState,
    private val gateway: ProbeApiGateway,
    private val prober: ProbeProber,
    private val environment: ProbeEnvironment,
) {
    /**
     * One foreground-session slice: the app is open and in use, so this
     * is where most of the work happens (design §5). Runs at most once
     * per process start; the frequency key and the daily cap bound it
     * further, and the WorkManager slice covers the background half.
     */
    suspend fun runSessionSlice(): ProbeRunResult = runOnce()

    /** The background slice the [com.raddstream.app.work.ProbeWorker] runs. */
    suspend fun runBackgroundSlice(): ProbeRunResult = runOnce()

    private suspend fun runOnce(): ProbeRunResult {
        val config = settings.probeConfig.first()
        val userEnabled = settings.probeUserEnabled.first()
        if (!config.enabled || !userEnabled || config.dailyCap == 0) return ProbeRunResult.Disabled
        if (!environment.hasInternet()) return ProbeRunResult.NoInternet
        if (environment.isBatterySaverOn()) return ProbeRunResult.BatterySaver
        if (environment.isPlaybackActive() || environment.isDownloadActive()) {
            return ProbeRunResult.Busy
        }
        val nowMs = environment.nowMs()
        if (nowMs < state.reportBlockedUntilMs()) return ProbeRunResult.RateLimited
        // The frequency key is the coverage cadence: a device inside its
        // window gets no NEW assignment, but pending results still flush —
        // a report is not new work, and holding it past the batch window
        // would only age the leases it names.
        val windowMs = config.frequency.windowMs
        val lastAssign = state.lastAssignAtMs()
        if (windowMs > 0 && lastAssign > 0 && nowMs - lastAssign < windowMs) {
            return flushPending(config)
        }
        if (state.sentToday(nowMs) >= config.dailyCap) return ProbeRunResult.DailyCap

        val token = tokenStore.getOrCreate()
        val baseUrl = runCatching { gateway.baseUrl() }.getOrNull()
            ?: return ProbeRunResult.NoServer
        val assign = try {
            gateway.assign(token, config.batchSize)
        } catch (e: HttpException) {
            if (e.code() == 429) recordRateLimit(e, nowMs)
            return ProbeRunResult.AssignFailed
        } catch (_: Exception) {
            return ProbeRunResult.AssignFailed
        }
        if (!assign.probeEnabled) return ProbeRunResult.ServerDisabled
        state.setLastAssignAtMs(nowMs)
        if (assign.assignments.isEmpty()) return flushPending(config)

        val results = mutableListOf<com.raddstream.app.network.models.ProbeReportResult>()
        for (assignment in assign.assignments.take(config.batchSize)) {
            // Yield BETWEEN probes, not just before the batch: a Play tap
            // mid-batch stops the next probe, and the unprobed remainder
            // simply stays unassigned work for another device.
            if (environment.isPlaybackActive() || environment.isDownloadActive()) break
            if (!environment.hasInternet()) break
            val result = runCatching {
                prober.probe(baseUrl, assignment.streamId, environment.deviceForm())
            }.getOrNull() ?: continue
            results += result
        }
        if (results.isNotEmpty()) state.addPending(results, environment.nowMs())
        return flushPending(config)
    }

    /**
     * Send the pending results as ONE batch call. Nothing here ever
     * sends one call per result: the whole pending queue (capped at 100
     * and at the day's remaining cap) goes in a single request, and a
     * failure leaves the queue stored for the next run.
     */
    private suspend fun flushPending(config: ProbeConfig): ProbeRunResult {
        val nowMs = environment.nowMs()
        if (nowMs < state.reportBlockedUntilMs()) return ProbeRunResult.RateLimited
        if (nowMs - state.lastBatchAtMs() < ProbeStore.MIN_BATCH_INTERVAL_MS) {
            return ProbeRunResult.TooSoon
        }
        val pending = state.pendingResults(nowMs)
        if (pending.isEmpty()) return ProbeRunResult.NoWork
        val remainingToday = config.dailyCap - state.sentToday(nowMs)
        if (remainingToday <= 0) return ProbeRunResult.DailyCap
        val batch = pending
            .take(ProbeStore.MAX_RESULTS_PER_BATCH)
            .take(remainingToday)
        val token = tokenStore.getOrCreate()
        try {
            gateway.report(token, ProbeReportRequest(environment.appVersion(), batch))
        } catch (e: HttpException) {
            // 429 + Retry-After is obeyed, not retried: the results stay
            // queued, the back-off is recorded, and the next run waits.
            if (e.code() == 429) recordRateLimit(e, nowMs)
            return ProbeRunResult.ReportFailed
        } catch (_: Exception) {
            return ProbeRunResult.ReportFailed
        }
        // The server drops what it will not store (expired lease, unknown
        // handle) and counts it; either way this device has no more claim
        // on those samples, so the whole sent batch leaves the queue.
        state.removeReported(batch)
        state.recordBatchSent(batch.size, nowMs)
        return ProbeRunResult.Reported(batch.size)
    }

    private suspend fun recordRateLimit(error: HttpException, nowMs: Long) {
        val retryAfter = parseRetryAfterSeconds(error.response()?.headers()?.get("Retry-After"))
        val waitMs = (retryAfter ?: DEFAULT_RETRY_AFTER_SECONDS) * 1000L
        state.setReportBlockedUntilMs(nowMs + waitMs)
    }

    companion object {
        /** When a 429 carries no usable Retry-After, wait the batch interval. */
        const val DEFAULT_RETRY_AFTER_SECONDS: Long = 300

        /**
         * `Retry-After` as seconds until the next attempt is allowed, or
         * null when the header is absent or unparseable. Accepts both
         * forms the server sends: delay-seconds (`"120"`) and an HTTP
         * date. Clamped to 1 s .. 1 day, so a corrupt header can neither
         * spin the client nor silence it for a week.
         */
        fun parseRetryAfterSeconds(value: String?, nowMs: Long = System.currentTimeMillis()): Long? {
            val raw = value?.trim().orEmpty()
            if (raw.isEmpty()) return null
            raw.toLongOrNull()?.let { return it.coerceIn(1L, 86_400L) }
            val date = runCatching {
                SimpleDateFormat("EEE, dd MMM yyyy HH:mm:ss z", Locale.US).parse(raw)
            }.getOrNull() ?: return null
            val seconds = (date.time - nowMs) / 1000L
            return seconds.coerceIn(1L, 86_400L)
        }
    }
}
