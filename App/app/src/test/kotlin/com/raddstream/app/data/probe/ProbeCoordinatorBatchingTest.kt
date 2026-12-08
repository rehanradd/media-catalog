package com.raddstream.app.data.probe

import com.raddstream.app.network.models.ProbeAssignResponse
import com.raddstream.app.network.models.ProbeAssignment
import com.raddstream.app.network.models.ProbeReportRequest
import com.raddstream.app.network.models.ProbeReportResponse
import com.raddstream.app.network.models.ProbeReportResult
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

/**
 * The batching hard rule (design §2, owner 01:55 PKT 8 Dec) and the 429
 * back-off, pinned without a server: results accumulate locally and
 * leave in ONE batch call, and a 429 + `Retry-After` is obeyed, never
 * retried immediately.
 */
class ProbeCoordinatorBatchingTest {

    private class FakeSettings(
        config: ProbeConfig = ProbeConfig(batchSize = 10, dailyCap = 100),
        userEnabled: Boolean = true,
    ) : ProbeSettingsSource {
        override val probeConfig: Flow<ProbeConfig> = MutableStateFlow(config)
        override val probeUserEnabled: Flow<Boolean> = MutableStateFlow(userEnabled)
    }

    private class FakeToken : ProbeTokenSource {
        override suspend fun getOrCreate(): String = "11111111-2222-3333-4444-555555555555"
    }

    private class FakeState : ProbeState {
        var pending: MutableList<ProbeReportResult> = mutableListOf()
        var lastAssignAtMs: Long = 0L
        var lastBatchAtMs: Long = 0L
        var blockedUntilMs: Long = 0L
        var sentTodayCount: Int = 0

        override suspend fun pendingResults(nowMs: Long): List<ProbeReportResult> = pending.toList()
        override suspend fun addPending(results: List<ProbeReportResult>, nowMs: Long) {
            pending += results
        }
        override suspend fun removeReported(reported: List<ProbeReportResult>) {
            val keys = reported.map { it.streamId }.toSet()
            pending.removeAll { it.streamId in keys }
        }
        override suspend fun lastAssignAtMs(): Long = lastAssignAtMs
        override suspend fun setLastAssignAtMs(nowMs: Long) { lastAssignAtMs = nowMs }
        override suspend fun lastBatchAtMs(): Long = lastBatchAtMs
        override suspend fun reportBlockedUntilMs(): Long = blockedUntilMs
        override suspend fun setReportBlockedUntilMs(untilMs: Long) { blockedUntilMs = untilMs }
        override suspend fun sentToday(nowMs: Long): Int = sentTodayCount
        override suspend fun recordBatchSent(count: Int, nowMs: Long) {
            sentTodayCount += count
            lastBatchAtMs = nowMs
        }
    }

    private class FakeGateway(
        var assignments: List<String> = listOf("handle-1", "handle-2", "handle-3"),
        var reportError: HttpException? = null,
    ) : ProbeApiGateway {
        var assignCalls = 0
        val reportCalls = mutableListOf<ProbeReportRequest>()

        override suspend fun baseUrl(): String = "https://example.invalid"
        override suspend fun assign(deviceToken: String, limit: Int): ProbeAssignResponse =
            ProbeAssignResponse(
                ok = true, probeEnabled = true,
                assignments = assignments.take(limit).map { ProbeAssignment(streamId = it) },
            ).also { assignCalls++ }

        override suspend fun report(deviceToken: String, body: ProbeReportRequest): ProbeReportResponse {
            reportError?.let { throw it }
            reportCalls += body
            return ProbeReportResponse(ok = true, accepted = body.results.size, stored = body.results.size)
        }
    }

    private class FakeProber : ProbeProber {
        override suspend fun probe(baseUrl: String, streamId: String, deviceForm: String): ProbeReportResult =
            ProbeReportResult(
                streamId = streamId, ok = true, httpStatus = 200,
                protocol = "progressive", contentType = "video/mp4",
                streamable = true, downloadable = true,
                checkedAt = 1_700_000_000.0, appVersion = "test", deviceForm = deviceForm,
            )
    }

    private class FakeEnvironment(
        var internet: Boolean = true,
        var batterySaver: Boolean = false,
        var playback: Boolean = false,
        var download: Boolean = false,
        var now: Long = 1_700_000_000_000L,
    ) : ProbeEnvironment {
        override fun hasInternet(): Boolean = internet
        override fun isBatterySaverOn(): Boolean = batterySaver
        override fun isPlaybackActive(): Boolean = playback
        override fun isDownloadActive(): Boolean = download
        override fun deviceForm(): String = "phone"
        override fun appVersion(): String = "test"
        override fun nowMs(): Long = now
    }

    private fun coordinator(
        settings: ProbeSettingsSource = FakeSettings(),
        state: FakeState = FakeState(),
        gateway: FakeGateway = FakeGateway(),
        environment: ProbeEnvironment = FakeEnvironment(),
    ) = ProbeCoordinator(
        settings = settings,
        tokenStore = FakeToken(),
        state = state,
        gateway = gateway,
        prober = FakeProber(),
        environment = environment,
    )

    private fun http429(retryAfter: String?): HttpException {
        val raw = okhttp3.Response.Builder()
            .request(Request.Builder().url("https://example.invalid/api/v2/probes/report").build())
            .protocol(Protocol.HTTP_1_1)
            .code(429).message("Too Many Requests")
            .apply { retryAfter?.let { header("Retry-After", it) } }
            .build()
        return HttpException(Response.error<ProbeReportResponse>("".toResponseBody("application/json".toMediaTypeOrNull()), raw))
    }

    @Test
    fun `three probes leave in one batch call, never one call per check`() = runBlocking {
        val state = FakeState()
        val gateway = FakeGateway()
        val result = coordinator(state = state, gateway = gateway).runSessionSlice()

        assertEquals(ProbeRunResult.Reported(3), result)
        assertEquals(1, gateway.assignCalls)
        assertEquals(1, gateway.reportCalls.size)
        assertEquals(3, gateway.reportCalls.single().results.size)
        assertEquals(listOf("handle-1", "handle-2", "handle-3"), gateway.reportCalls.single().results.map { it.streamId })
        assertTrue(state.pending.isEmpty())
    }

    @Test
    fun `a second run inside five minutes sends no second batch`() = runBlocking {
        val state = FakeState()
        val gateway = FakeGateway()
        val env = FakeEnvironment()
        val c = coordinator(state = state, gateway = gateway, environment = env)
        c.runSessionSlice()
        env.now += 60_000L
        val second = c.runSessionSlice()

        assertEquals(ProbeRunResult.TooSoon, second)
        assertEquals(1, gateway.reportCalls.size)
    }

    @Test
    fun `a 429 keeps the results queued and blocks the next run until Retry-After passes`() = runBlocking {
        val state = FakeState()
        val gateway = FakeGateway(reportError = http429("120"))
        val env = FakeEnvironment()
        val c = coordinator(state = state, gateway = gateway, environment = env)

        val first = c.runSessionSlice()
        assertEquals(ProbeRunResult.ReportFailed, first)
        assertEquals(0, gateway.reportCalls.size)
        assertEquals(3, state.pending.size)
        assertEquals(env.now + 120_000L, state.blockedUntilMs)

        // Inside the back-off: no assign, no report, no retry.
        gateway.reportError = null
        val second = c.runSessionSlice()
        assertEquals(ProbeRunResult.RateLimited, second)
        assertEquals(1, gateway.assignCalls)
        assertEquals(0, gateway.reportCalls.size)

        // After the back-off passes: the queued results go out in one batch.
        env.now += 121_000L
        val third = c.runSessionSlice()
        assertEquals(ProbeRunResult.Reported(3), third)
        assertEquals(1, gateway.reportCalls.size)
        assertTrue(state.pending.isEmpty())
    }

    @Test
    fun `a 429 without Retry-After waits the batch interval`() = runBlocking {
        val state = FakeState()
        val gateway = FakeGateway(reportError = http429(null))
        val c = coordinator(state = state, gateway = gateway)
        c.runSessionSlice()
        assertEquals(1_700_000_000_000L + 300_000L, state.blockedUntilMs)
    }

    @Test
    fun `disabled config and the user toggle both stop assignments entirely`() = runBlocking {
        val gatewayOff = FakeGateway()
        coordinator(settings = FakeSettings(config = ProbeConfig(enabled = false)), gateway = gatewayOff)
            .runSessionSlice()
        assertEquals(0, gatewayOff.assignCalls)

        val gatewayUserOff = FakeGateway()
        coordinator(settings = FakeSettings(userEnabled = false), gateway = gatewayUserOff)
            .runSessionSlice()
        assertEquals(0, gatewayUserOff.assignCalls)
    }

    @Test
    fun `a daily cap of zero stops assignments entirely`() = runBlocking {
        val gateway = FakeGateway()
        coordinator(settings = FakeSettings(config = ProbeConfig(dailyCap = 0)), gateway = gateway)
            .runSessionSlice()
        assertEquals(0, gateway.assignCalls)
    }

    @Test
    fun `playback active yields before any assignment`() = runBlocking {
        val gateway = FakeGateway()
        val result = coordinator(gateway = gateway, environment = FakeEnvironment(playback = true))
            .runSessionSlice()
        assertEquals(ProbeRunResult.Busy, result)
        assertEquals(0, gateway.assignCalls)
    }

    @Test
    fun `an active download yields before any assignment`() = runBlocking {
        val gateway = FakeGateway()
        val result = coordinator(gateway = gateway, environment = FakeEnvironment(download = true))
            .runSessionSlice()
        assertEquals(ProbeRunResult.Busy, result)
        assertEquals(0, gateway.assignCalls)
    }

    @Test
    fun `no internet and battery saver both pause without calling the server`() = runBlocking {
        val gatewayNoNet = FakeGateway()
        assertEquals(
            ProbeRunResult.NoInternet,
            coordinator(gateway = gatewayNoNet, environment = FakeEnvironment(internet = false)).runSessionSlice(),
        )
        assertEquals(0, gatewayNoNet.assignCalls)

        val gatewaySaver = FakeGateway()
        assertEquals(
            ProbeRunResult.BatterySaver,
            coordinator(gateway = gatewaySaver, environment = FakeEnvironment(batterySaver = true)).runSessionSlice(),
        )
        assertEquals(0, gatewaySaver.assignCalls)
    }

    @Test
    fun `a reached daily cap stops assignments`() = runBlocking {
        val state = FakeState().also { it.sentTodayCount = 100 }
        val gateway = FakeGateway()
        val result = coordinator(state = state, gateway = gateway).runSessionSlice()
        assertEquals(ProbeRunResult.DailyCap, result)
        assertEquals(0, gateway.assignCalls)
    }

    @Test
    fun `Retry-After parses delay seconds and HTTP dates, and ignores garbage`() {
        val now = 1_700_000_000_000L
        assertEquals(120L, ProbeCoordinator.parseRetryAfterSeconds("120", now))
        assertEquals(1L, ProbeCoordinator.parseRetryAfterSeconds("0", now))
        assertEquals(86_400L, ProbeCoordinator.parseRetryAfterSeconds("999999", now))
        assertNull(ProbeCoordinator.parseRetryAfterSeconds(null, now))
        assertNull(ProbeCoordinator.parseRetryAfterSeconds("soon", now))
        assertNull(ProbeCoordinator.parseRetryAfterSeconds("", now))
        // An HTTP date 60 s out.
        val date = java.text.SimpleDateFormat("EEE, dd MMM yyyy HH:mm:ss z", java.util.Locale.US)
            .apply { timeZone = java.util.TimeZone.getTimeZone("GMT") }
            .format(java.util.Date(now + 60_000L))
        assertEquals(60L, ProbeCoordinator.parseRetryAfterSeconds(date, now))
    }
}
