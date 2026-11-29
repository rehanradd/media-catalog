package com.raddstream.app.diagnostics.debug

import android.content.Context
import androidx.navigation.NavGraphBuilder
import androidx.navigation.compose.composable
import com.raddstream.app.diagnostics.ApiEndpointStats
import com.raddstream.app.diagnostics.Diagnostics
import com.raddstream.app.diagnostics.DiagnosticsEvent
import com.raddstream.app.diagnostics.DiagnosticsSeverity
import com.raddstream.app.diagnostics.DiagnosticsType
import com.raddstream.app.diagnostics.PostHealthOutcome
import com.raddstream.app.diagnostics.PostHealthStats
import com.raddstream.app.diagnostics.SLOW_API_MS
import com.raddstream.app.network.ApiOutcome
import com.raddstream.app.network.apiEndpointName
import com.raddstream.app.network.apiFailureCauseByName
import com.raddstream.app.network.classifyApiCallByName
import com.raddstream.app.ui.navigation.Screen
import java.io.File
import java.net.URI
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID
import java.util.zip.GZIPInputStream
import java.util.zip.GZIPOutputStream
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * The debug implementation of [Diagnostics] (APP-13, review B-2). Lives in
 * `src/debug`, so no release build compiles it — the release build gets
 * [com.raddstream.app.diagnostics.NoOpDiagnostics] instead.
 *
 * Why an object and not an injected repository: the record sites are places
 * Hilt cannot reach cheaply — an OkHttp interceptor lambda, a plain
 * `MediaSessionService`, a `DisposableEffect` listener — and the store must
 * exist before any screen is opened. One ring buffer, read everywhere,
 * written only through [record]; reached from `src/main` only through the
 * [com.raddstream.app.diagnostics.DiagnosticsBus] holder.
 *
 * What it holds: redacted structured events, newest last, at most
 * [MAX_EVENTS] (review R-1: 5,000). The buffer is persisted ONLY on
 * graceful shutdown ([persist], called when the diagnostics screen leaves)
 * to a private app-internal file (JSONL + GZIP); a process death clears
 * the in-memory buffer, and the only thing that ever leaves the phone is
 * the explicit export the viewer shares from the screen. No titles beyond
 * what the viewer is already looking at, no account identifiers, no install
 * id, no sync key, no URL query string, no playback handle.
 *
 * Redaction (review B-1): [record] sanitizes every free-text field FIRST
 * ([DiagnosticsRedactor.redactText] + truncate to 200 chars), then runs the
 * second-pass safety check: a field that still holds a credential value
 * becomes `***REDACTED-UNSAFE***` instead of being stored. Never throws and
 * never blocks the caller longer than a buffer append — recording must never
 * slow a hot path (notably the OkHttp interceptor, whose duration is
 * measured with `System.nanoTime()` BEFORE any recording happens).
 */
object DebugDiagnostics : Diagnostics {

    /** Ring-buffer cap (review R-1: ~5,000 events ≈ 2 MB). */
    const val MAX_EVENTS: Int = 5_000

    /** Private persisted buffer, written only on graceful shutdown (R-1). */
    const val PERSIST_FILE_NAME: String = "diagnostics.log.gz"

    private val lock = Any()
    private val buffer = ArrayDeque<DiagnosticsEvent>()
    private var nextId = 1L
    private val countersMap = mutableMapOf<String, Long>()
    private var dropped = 0L

    /**
     * The per-session UUID (review R-3): generated once per process, stamped
     * on every event, shown in the Session tab and the export header, so a
     * diagnostics export can be matched to a Crashlytics report by time and
     * version manually. It is NOT an install id and NOT an account id.
     */
    override val sessionId: String = UUID.randomUUID().toString()

    /**
     * Process start as the recorder observes it: the first [record] call.
     * Labelled exactly that way in the export header — it is NOT login time
     * and NOT install time.
     */
    @Volatile
    override var sessionStartedMs: Long = 0L
        private set

    /**
     * Server-clock offset in ms (review R-4): `Date` header minus device
     * time, from the most recent API response that carried one. Shown in the
     * Session tab; displayed event times are NOT adjusted (durations are
     * differences, so clock skew cannot affect slow-call detection).
     */
    @Volatile
    override var clockOffsetMs: Long = 0L
        private set

    private val _events = MutableStateFlow<List<DiagnosticsEvent>>(emptyList())
    override val events: StateFlow<List<DiagnosticsEvent>> = _events.asStateFlow()

    private val _counters = MutableStateFlow<Map<String, Long>>(emptyMap())
    override val counters: StateFlow<Map<String, Long>> = _counters.asStateFlow()

    /**
     * Diagnostics overhaul (2026-11-29): per-endpoint API totals, fed by
     * [recordApi] under the same lock as the buffer — one cheap map
     * update per call, no disk I/O on the network thread, no second
     * pass over the buffer. Session-scoped: [clear] resets it.
     */
    private val apiStatsMap = mutableMapOf<String, ApiEndpointStats>()
    private val _apiStats = MutableStateFlow<Map<String, ApiEndpointStats>>(emptyMap())
    override val apiStats: StateFlow<Map<String, ApiEndpointStats>> = _apiStats.asStateFlow()

    /**
     * Chunk 2 (2026-11-29, D-GAP-1): per-post health, keyed by post id
     * (as a string). Failure-focused: a post gets a row only after a
     * dead end, a failed play, or a failed similar-rail load.
     * Session-scoped: [clear] resets it.
     */
    private val postHealthMap = mutableMapOf<String, PostHealthStats>()
    private val _postHealth = MutableStateFlow<Map<String, PostHealthStats>>(emptyMap())
    override val postHealth: StateFlow<Map<String, PostHealthStats>> = _postHealth.asStateFlow()

    /**
     * Chunk 2 (D-GAP-5): per-endpoint failure-cause counts, so the
     * stats keep the why after the ring-buffer events are evicted.
     * Keyed by endpoint, then by the cause string of that call.
     */
    private val causeCountsMap = mutableMapOf<String, MutableMap<String, Long>>()

    private val _droppedCount = MutableStateFlow(0L)
    override val droppedCount: StateFlow<Long> = _droppedCount.asStateFlow()

    override fun isEnabled(): Boolean = true

    /**
     * Record one event. Redacts every free-text field first, truncates to
     * 200 chars, then runs the second-pass safety check. Stamps the
     * recorder's own id, the session UUID, and a monotonic capture time.
     */
    override fun record(event: DiagnosticsEvent) {
        val safe = event.copy(
            id = 0L, // Replaced with the recorder's own sequence below.
            timestampNs = if (event.timestampNs != 0L) event.timestampNs else System.nanoTime(),
            sessionId = sessionId,
            summary = sanitize(event.summary),
            detail = event.detail?.let { sanitize(it) },
            title = event.title?.let { sanitize(it) },
            error = event.error?.let { sanitize(it) },
        )
        synchronized(lock) {
            if (sessionStartedMs == 0L) sessionStartedMs = event.timestampMs
            buffer.addLast(safe.copy(id = nextId++))
            while (buffer.size > MAX_EVENTS) {
                buffer.removeFirst()
                dropped++
            }
            _events.value = buffer.toList()
            _droppedCount.value = dropped
        }
    }

    /** Convenience record: timestamps with [System.currentTimeMillis]. */
    fun record(
        type: DiagnosticsType,
        severity: DiagnosticsSeverity,
        summary: String,
        detail: String? = null,
        screen: String? = null,
        title: String? = null,
        quality: String? = null,
        host: String? = null,
        error: String? = null,
        durationMs: Long? = null,
        outcome: ApiOutcome? = null,
        timestampMs: Long = System.currentTimeMillis(),
    ) {
        record(
            DiagnosticsEvent(
                id = 0L,
                timestampMs = timestampMs,
                type = type,
                severity = severity,
                summary = summary,
                detail = detail,
                screen = screen,
                title = title,
                quality = quality,
                host = host,
                error = error,
                durationMs = durationMs,
                outcome = outcome?.name,
            ),
        )
    }

    /**
     * Record one API call from the OkHttp timing interceptor. The path is
     * shown without scheme/host/query credentials; the host goes in [host].
     * A media-pattern or token-bearing URL drops in full
     * (`***REDACTED***` as the path, no host). Resolve-path calls
     * (`/api/v2/play`, `/api/v2/resolve*`, `/api/v1/stream`) are type
     * RESOLVER — they are the client-visible half of every resolver
     * decision — everything else is type API. `dateHeader` is the response
     * `Date` header, for the R-4 clock offset.
     *
     * Diagnostics overhaul (2026-11-29): every call now carries its
     * [ApiOutcome] and its human cause. The interceptor passes both
     * from the live failure; when they are null (an old call site),
     * they are classified here from status + failure name, so no call
     * can ever land in Problems without a why again. The summary names
     * the endpoint (ids folded to `{id}`, query never shown), the
     * outcome and the cause; the per-endpoint counters get one cheap
     * update under the same lock. NO_DATA is a WARNING, never an ERROR
     * — an empty answer is an answer, not a failure — and a slow
     * success stays a WARNING with its duration in the cause.
     */
    override fun recordApi(
        method: String,
        url: String,
        status: Int?,
        durationMs: Long,
        failure: String?,
        dateHeader: String?,
        outcome: ApiOutcome?,
        cause: String?,
        emptyBody: Boolean,
    ) {
        if (dateHeader != null) noteDateHeader(dateHeader)
        val redacted = DiagnosticsRedactor.redactUrl(url)
        val host = if (redacted == DiagnosticsRedactor.REDACTED) null
        else runCatching { URI(redacted).host }.getOrNull()
        val path = displayPathOf(redacted)
        val endpoint = apiEndpointName(method, path)
        val resolvedOutcome = outcome
            ?: classifyApiCallByName(status, failure, durationMs, emptyBody)
        val resolvedCause = cause
            ?: apiFailureCauseByName(failure, status, durationMs, emptyBody)
        val isResolveCall = path.startsWith("/api/v2/play") ||
            path.startsWith("/api/v2/resolve") ||
            path.startsWith("/api/v1/stream")
        val type = if (isResolveCall) DiagnosticsType.RESOLVER else DiagnosticsType.API
        val severity = when (resolvedOutcome) {
            ApiOutcome.TIMEOUT, ApiOutcome.NETWORK_ERROR, ApiOutcome.SERVER_ERROR ->
                DiagnosticsSeverity.ERROR
            ApiOutcome.SLOW, ApiOutcome.NO_DATA -> DiagnosticsSeverity.WARNING
            ApiOutcome.OK -> DiagnosticsSeverity.INFO
        }
        val summary = buildString {
            append(method)
            append(' ')
            append(path)
            append(" → ")
            append(status?.toString() ?: "no response")
            append(" in ")
            append(durationMs)
            append("ms")
            if (durationMs > SLOW_API_MS) append(" (slow)")
            if (resolvedOutcome != ApiOutcome.OK) append(" · ${resolvedOutcome.name.lowercase()}")
            if (resolvedCause != null) append(" — $resolvedCause")
        }
        record(
            type = type,
            severity = severity,
            summary = summary,
            detail = failure,
            host = host,
            error = resolvedCause,
            durationMs = durationMs,
            outcome = resolvedOutcome,
        )
        recordApiStats(endpoint, resolvedOutcome, durationMs, resolvedCause)
    }

    /** One cheap per-endpoint counter update, under the buffer lock. */
    private fun recordApiStats(
        endpoint: String,
        outcome: ApiOutcome,
        durationMs: Long,
        cause: String? = null,
    ) {
        synchronized(lock) {
            val prev = apiStatsMap[endpoint] ?: ApiEndpointStats(endpoint)
            val isSlow = durationMs > SLOW_API_MS
            // Chunk 2 (D-GAP-5): keep the why with the counts. A call
            // with no cause (an OK call, a slow call with no failure)
            // leaves the cause fields alone; a failing call counts its
            // cause and becomes the latest. The dominant cause only
            // changes hands when a challenger count is strictly greater
            // — a tie keeps the incumbent, so the value is stable
            // instead of flickering between two equal causes.
            var dominantCause = prev.dominantCause
            if (cause != null) {
                val counts = causeCountsMap.getOrPut(endpoint) { mutableMapOf() }
                val newCount = (counts[cause] ?: 0L) + 1
                counts[cause] = newCount
                val dominantCount = dominantCause?.let { counts[it] ?: 0L } ?: 0L
                if (newCount > dominantCount) dominantCause = cause
            }
            apiStatsMap[endpoint] = prev.copy(
                total = prev.total + 1,
                ok = prev.ok + if (outcome == ApiOutcome.OK) 1 else 0,
                slow = prev.slow + if (isSlow) 1 else 0,
                timeout = prev.timeout + if (outcome == ApiOutcome.TIMEOUT) 1 else 0,
                networkError = prev.networkError + if (outcome == ApiOutcome.NETWORK_ERROR) 1 else 0,
                serverError = prev.serverError + if (outcome == ApiOutcome.SERVER_ERROR) 1 else 0,
                noData = prev.noData + if (outcome == ApiOutcome.NO_DATA) 1 else 0,
                lastDurationMs = durationMs,
                maxDurationMs = maxOf(prev.maxDurationMs, durationMs),
                lastCause = cause ?: prev.lastCause,
                dominantCause = dominantCause,
            )
            _apiStats.value = apiStatsMap.toMap()
        }
    }

    /** Record a navigation: the destination route, query stripped. */
    override fun recordNavigation(route: String?) {
        val clean = route?.substringBefore('?')?.takeIf { it.isNotBlank() } ?: return
        record(
            type = DiagnosticsType.NAVIGATION,
            severity = DiagnosticsSeverity.INFO,
            summary = "Opened $clean",
            screen = clean,
        )
    }

    /** Record a playback attempt, error, or failover hop. */
    override fun recordPlayback(
        severity: DiagnosticsSeverity,
        summary: String,
        title: String?,
        quality: String?,
        detail: String?,
        error: String?,
        durationMs: Long?,
    ) {
        record(
            type = DiagnosticsType.PLAYBACK,
            severity = severity,
            summary = summary,
            detail = detail,
            screen = "player",
            title = title,
            quality = quality,
            error = error,
            durationMs = durationMs,
        )
    }

    /** Record a download outcome (completion or failure). */
    override fun recordDownload(
        severity: DiagnosticsSeverity,
        summary: String,
        title: String?,
        quality: String?,
        detail: String?,
        error: String?,
    ) {
        record(
            type = DiagnosticsType.DOWNLOAD,
            severity = severity,
            summary = summary,
            detail = detail,
            screen = "downloads",
            title = title,
            quality = quality,
            error = error,
        )
    }

    /**
     * Chunk 2 (2026-11-29, D-GAP-1 + D-GAP-4): one post-health hit.
     * Updates the per-post aggregate AND records one event, so the hit
     * is visible in the timeline and the Problems ranking as well as in
     * [postHealth]. A blank post id records nothing — the aggregate is
     * keyed by the id, and a hit without one cannot be ranked. The cause
     * is viewer-words (the dead-end sentence, the playback error summary,
     * the rail cause), already sanitized by [record] like every other
     * free-text field.
     */
    override fun recordPostHealth(
        postId: String,
        title: String?,
        outcome: PostHealthOutcome,
        cause: String?,
    ) {
        if (postId.isBlank()) return
        val nowMs = System.currentTimeMillis()
        val (type, severity, summary) = when (outcome) {
            PostHealthOutcome.DEAD_END -> Triple(
                DiagnosticsType.APP,
                DiagnosticsSeverity.ERROR,
                "Dead end: ${title ?: "Post $postId"}",
            )
            PostHealthOutcome.PLAYBACK_FAILED -> Triple(
                DiagnosticsType.PLAYBACK,
                DiagnosticsSeverity.ERROR,
                "Playback failed: ${title ?: "Post $postId"}",
            )
            PostHealthOutcome.RAIL_FAILED -> Triple(
                DiagnosticsType.APP,
                DiagnosticsSeverity.WARNING,
                "Similar rail failed: ${title ?: "Post $postId"}",
            )
        }
        synchronized(lock) {
            val prev = postHealthMap[postId] ?: PostHealthStats(postId = postId)
            postHealthMap[postId] = prev.copy(
                title = title ?: prev.title,
                total = prev.total + 1,
                deadEnds = prev.deadEnds + if (outcome == PostHealthOutcome.DEAD_END) 1 else 0,
                playbackFailures = prev.playbackFailures +
                    if (outcome == PostHealthOutcome.PLAYBACK_FAILED) 1 else 0,
                railFailures = prev.railFailures +
                    if (outcome == PostHealthOutcome.RAIL_FAILED) 1 else 0,
                lastCause = cause ?: prev.lastCause,
                lastFailureMs = nowMs,
            )
            _postHealth.value = postHealthMap.toMap()
        }
        record(
            type = type,
            severity = severity,
            summary = summary,
            detail = cause,
            screen = "detail/$postId",
            title = title,
            error = cause,
            timestampMs = nowMs,
        )
    }

    /**
     * Chunk 2 (2026-11-29, D-GAP-2): the last crash as one event, so
     * it joins the timeline, the Problems ranking and the export
     * instead of living only on the Crash tab. The trace format comes
     * from `Telemetry` (line 1 `time=<ms>`, line 2 `thread=<name>`,
     * then the exception's `stackTraceToString()`): the signature is
     * the `time=` value when present, else the exception line — the
     * one stable thing that identifies THIS crash across reads. A
     * crash already in the buffer (same signature) is not recorded
     * twice: the screen re-reads the same trace on every open, and a
     * re-read is a repeat, not a new crash. The check and the record
     * run under the same lock — `record` re-enters `synchronized`
     * (reentrant), so no second crash can slip between them. A null or
     * blank trace records nothing. The trace itself is never changed
     * here; that stays with Telemetry.
     *
     * Limitation, by design: the file holds only the last crash, so a
     * crash that overwrote an earlier one is unrecoverable — this
     * records the one that survived.
     */
    override fun recordCrash(trace: String?) {
        if (trace.isNullOrBlank()) return
        val lines = trace.lines()
        val timeLine = lines.firstOrNull { it.startsWith("time=") }
        val exceptionLine = lines.firstOrNull { it.isNotBlank() && !it.startsWith("time=") && !it.startsWith("thread=") }
            ?: return
        val signature = timeLine ?: exceptionLine
        // Compare against the stored form: record() sanitizes (truncates
        // + redacts) the detail before storing it, so a long exception
        // line would never equal its raw self on the second read and
        // the same crash would be recorded twice.
        val storedSignature = sanitize(signature)
        val crashMs = timeLine
            ?.removePrefix("time=")
            ?.toLongOrNull()
            ?: System.currentTimeMillis()
        synchronized(lock) {
            val alreadyRecorded = buffer.any { event ->
                event.type == DiagnosticsType.APP &&
                    event.summary.startsWith("Crash in previous session") &&
                    event.detail == storedSignature
            }
            if (alreadyRecorded) return
            record(
                type = DiagnosticsType.APP,
                severity = DiagnosticsSeverity.ERROR,
                summary = "Crash in previous session: $exceptionLine",
                detail = storedSignature,
                timestampMs = crashMs,
            )
        }
    }

    /**
     * Feed one aggregate-counter increment (review N-6 — `Telemetry`
     * counters). Keeps a totals map for the Session tab and records one
     * low-frequency APP INFO event per increment, so the timeline can show
     * them. Counters fire once per attempt/error/completion, never per tick.
     */
    override fun recordCounter(name: String, value: Long) {
        synchronized(lock) {
            countersMap[name] = (countersMap[name] ?: 0L) + value
            _counters.value = countersMap.toMap()
        }
        record(
            type = DiagnosticsType.APP,
            severity = DiagnosticsSeverity.INFO,
            summary = "Counter $name +$value",
        )
    }

    override fun addDestination(builder: NavGraphBuilder, onBackClick: () -> Unit) {
        builder.composable(Screen.Diagnostics.route) {
            DiagnosticsScreen(onBackClick = onBackClick)
        }
    }

    /** Empty the buffer. The data is ephemeral by design; this is one tap. */
    override fun clear() {
        synchronized(lock) {
            buffer.clear()
            apiStatsMap.clear()
            // Chunk 2: the post-health rows and the per-endpoint cause
            // counts are session aggregates like apiStats — a clear
            // empties them too, or the Session tab would show stale
            // failures after the timeline was wiped.
            postHealthMap.clear()
            causeCountsMap.clear()
            _events.value = emptyList()
            _apiStats.value = emptyMap()
            _postHealth.value = emptyMap()
        }
        // Chunk 2.1 (2026-11-29): a wipe that leaves no trace is
        // indistinguishable from a process death — the build-2354 retest
        // saw Timeline 84→0 with no Clear tap in between, and no code
        // path in the tree can explain it (the Session rows are not
        // clickable, clear() is wired only to the Clear button, and
        // loadPersisted() never zeroes a live buffer). Leave one marker
        // event behind, so a future wipe always says what cleared it: a
        // marker means the Clear button was tapped; a zero with no marker
        // means something else emptied the buffer — e.g. the process died
        // and the buffer was never persisted. Recorded after the wipe,
        // under the same lock (record re-enters synchronized), so it is
        // the only event in the fresh buffer.
        record(
            type = DiagnosticsType.APP,
            severity = DiagnosticsSeverity.INFO,
            summary = "Diagnostics log cleared",
        )
    }

    /** A copy of the buffer, newest last. Mutating it affects nothing. */
    override fun snapshot(): List<DiagnosticsEvent> = synchronized(lock) { buffer.toList() }

    /**
     * Persist the buffer to a private app-internal file (review R-1), JSONL
     * + GZIP, one event per line. Called ONLY on graceful shutdown (the
     * diagnostics screen leaving) — never on a timer, never on a crash.
     * A failure to write is swallowed: diagnostics must never crash the app.
     */
    override fun persist(context: Context) {
        runCatching {
            val events = snapshot()
            val file = File(context.filesDir, PERSIST_FILE_NAME)
            GZIPOutputStream(file.outputStream().buffered()).use { gzip ->
                for (event in events) {
                    gzip.write((DiagnosticsExport.eventJsonLine(event) + "\n").toByteArray(Charsets.UTF_8))
                }
            }
        }
    }

    /**
     * Rehydrate a persisted buffer, if one exists. Loaded events keep their
     * stored session id; new events get this process's [sessionId]. A
     * corrupt or missing file reads as empty — never a crash, never a
     * partial buffer.
     */
    override fun loadPersisted(context: Context) {
        runCatching {
            val file = File(context.filesDir, PERSIST_FILE_NAME)
            if (!file.isFile) return
            val loaded = mutableListOf<DiagnosticsEvent>()
            GZIPInputStream(file.inputStream().buffered()).bufferedReader(Charsets.UTF_8).useLines { lines ->
                for (line in lines) {
                    DiagnosticsExport.parseEventJsonLine(line)?.let { loaded.add(it) }
                    if (loaded.size >= MAX_EVENTS) break
                }
            }
            if (loaded.isEmpty()) return
            synchronized(lock) {
                buffer.clear()
                buffer.addAll(loaded)
                nextId = (loaded.maxOfOrNull { it.id } ?: 0L) + 1L
                if (sessionStartedMs == 0L) {
                    sessionStartedMs = loaded.first().timestampMs
                }
                _events.value = buffer.toList()
            }
        }
    }

    /** Test-only reset: empties the buffer and the counters. */
    fun resetForTests() {
        synchronized(lock) {
            buffer.clear()
            countersMap.clear()
            apiStatsMap.clear()
            // Chunk 2: same reset for the post-health rows and the
            // per-endpoint cause counts, or a test that records a
            // failure would see the previous test's rows.
            postHealthMap.clear()
            causeCountsMap.clear()
            dropped = 0L
            _events.value = emptyList()
            _counters.value = emptyMap()
            _apiStats.value = emptyMap()
            _postHealth.value = emptyMap()
            _droppedCount.value = 0L
        }
    }

    private fun noteDateHeader(dateHeader: String) {
        val serverMs = runCatching {
            SimpleDateFormat("EEE, dd MMM yyyy HH:mm:ss zzz", Locale.US)
                .parse(dateHeader)?.time
        }.getOrNull() ?: return
        clockOffsetMs = serverMs - System.currentTimeMillis()
    }

    private fun sanitize(field: String): String {
        val truncated = DiagnosticsRedactor.truncate(field)
        val redacted = DiagnosticsRedactor.redactText(truncated)
        return if (DiagnosticsRedactor.isSafe(redacted)) redacted
        else DiagnosticsRedactor.REDACTED_UNSAFE
    }

    /**
     * Diagnostics overhaul (2026-11-29): the path only, the query NEVER
     * rides along — a query can carry an id, a work_ref or a token, and
     * the endpoint name is the path. (Previously the query was
     * re-appended for clean URLs; a `?work_ref=…` then landed in the
     * Problems row.)
     */
    private fun displayPathOf(redactedUrl: String): String {
        if (redactedUrl == DiagnosticsRedactor.REDACTED) return redactedUrl
        return try {
            val uri = URI(redactedUrl)
            uri.rawPath?.takeIf { it.isNotBlank() } ?: "/"
        } catch (_: Exception) {
            redactedUrl.substringBefore('?')
        }
    }
}
