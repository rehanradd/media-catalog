package com.raddstream.app.diagnostics

import android.content.Context
import androidx.navigation.NavGraphBuilder
import com.raddstream.app.network.ApiOutcome
import kotlinx.coroutines.flow.StateFlow

/**
 * The diagnostics contract (APP-13, review B-2). This interface is the ONLY
 * diagnostics surface `src/main` knows: every record site, the navigation
 * graph, the Settings entry and `Telemetry` talk to a [Diagnostics], never
 * to an implementation.
 *
 * Two implementations, one per build type:
 * - release: [NoOpDiagnostics] — every call is a no-op, `isEnabled()` is
 *   false, no screen is ever registered.
 * - debug: the debug implementation (in `src/debug`) — the ring buffer, the
 *   redactor, the screen, the export. A single debug-only Hilt module
 *   provides it; release has no binding at all, because the only
 *   `@Inject` consumer is the debug-only ViewModel. The Application
 *   installs it into [DiagnosticsBus] reflectively, debug builds only.
 *
 * Redaction contract (review B-1): `record*` NEVER stores raw input. The
 * debug implementation sanitizes inside `record()` — sanitize-inside is the
 * only shape possible under B-2, because `src/main` cannot call the
 * debug-only redactor — and it is strictly stronger than sanitize-at-site,
 * because a write-site cannot forget it.
 */
interface Diagnostics {

    /** False in release (NoOp); true in debug. The navigation gate. */
    fun isEnabled(): Boolean

    /** The live event stream, newest last. Empty in release. */
    val events: StateFlow<List<DiagnosticsEvent>>

    /** The per-process session UUID (review R-3). Empty in release. */
    val sessionId: String

    /** Process start as the recorder observes it (its first record). */
    val sessionStartedMs: Long

    /**
     * Server-clock offset in ms (`Date` header minus device time, review
     * R-4). 0 when no API response has carried a `Date` header yet.
     */
    val clockOffsetMs: Long

    /** Aggregate counters fed by [recordCounter] (review N-6). */
    val counters: StateFlow<Map<String, Long>>

    /**
     * Diagnostics overhaul (2026-11-29): per-endpoint API totals, keyed
     * by endpoint name ("GET /api/v1/posts/{id}" — ids already folded
     * away, never a query or a token). One row per endpoint the client
     * actually called this session, with slow counts beside the totals,
     * so the Session tab can say which endpoint was slow and how slow.
     * Session-scoped and in-memory only, like the event buffer: [clear]
     * resets it, and it is not persisted.
     */
    val apiStats: StateFlow<Map<String, ApiEndpointStats>>

    /** How many oldest events were evicted once the buffer filled (R-1). */
    val droppedCount: StateFlow<Long>

    /** Record one event. Sanitized inside; never throws. */
    fun record(event: DiagnosticsEvent)

    /**
     * Record one API call. The URL is redacted inside (media-pattern and
     * token-bearing URLs drop in full); `dateHeader` is the response `Date`
     * header when one arrived, for the R-4 clock offset.
     *
     * Diagnostics overhaul (2026-11-29): [outcome] is the call's
     * [ApiOutcome] and [cause] its short human cause (e.g. "timed out"),
     * both computed by the caller from the live failure — the recorder
     * classifies from status + failure name when they are null, so old
     * call sites keep working. [emptyBody] marks a 2xx that carried no
     * data, which classifies as NO_DATA, not an error.
     */
    fun recordApi(
        method: String,
        url: String,
        status: Int?,
        durationMs: Long,
        failure: String? = null,
        dateHeader: String? = null,
        outcome: ApiOutcome? = null,
        cause: String? = null,
        emptyBody: Boolean = false,
    )

    /** Record a navigation: the destination route, query stripped. */
    fun recordNavigation(route: String?)

    /** Record a playback attempt, error, or failover hop. */
    fun recordPlayback(
        severity: DiagnosticsSeverity,
        summary: String,
        title: String? = null,
        quality: String? = null,
        detail: String? = null,
        error: String? = null,
        durationMs: Long? = null,
    )

    /** Record a download outcome (completion or failure). */
    fun recordDownload(
        severity: DiagnosticsSeverity,
        summary: String,
        title: String? = null,
        quality: String? = null,
        detail: String? = null,
        error: String? = null,
    )

    /**
     * Feed one aggregate-counter increment (review N-6 — `Telemetry`
     * counters). The debug implementation keeps a totals map for the Session
     * tab and records one low-frequency APP INFO event per increment.
     */
    fun recordCounter(name: String, value: Long = 1L)

    /**
     * Register the diagnostics destination on [builder], or do nothing
     * (release). Called by the navigation graph unconditionally — the
     * implementation decides.
     */
    fun addDestination(builder: NavGraphBuilder, onBackClick: () -> Unit)

    /** Empty the buffer. */
    fun clear()

    /** A copy of the buffer, newest last. */
    fun snapshot(): List<DiagnosticsEvent>

    /**
     * Persist the buffer to a private app-internal file (review R-1).
     * Called only on graceful shutdown (the screen leaving); a no-op in
     * release.
     */
    fun persist(context: Context)

    /** Rehydrate a persisted buffer, if one exists. No-op in release. */
    fun loadPersisted(context: Context)
}

/**
 * Diagnostics overhaul (2026-11-29): one row of per-endpoint API totals
 * for the Session tab. `slow` counts every call slower than
 * [SLOW_API_MS], whatever its outcome — a slow no-data answer is slow
 * AND no-data, so the slow count is never lost inside another bucket.
 * `lastDurationMs` / `maxDurationMs` are the attribution: which
 * endpoint was slow, and how slow it got.
 */
data class ApiEndpointStats(
    val endpoint: String,
    val total: Long = 0L,
    val ok: Long = 0L,
    val slow: Long = 0L,
    val timeout: Long = 0L,
    val networkError: Long = 0L,
    val serverError: Long = 0L,
    val noData: Long = 0L,
    val lastDurationMs: Long = 0L,
    val maxDurationMs: Long = 0L,
) {
    /** One line for the Session tab, e.g. "12 calls · 3 slow · slowest 15003ms". */
    fun summaryLine(): String = buildString {
        append("$total call${if (total == 1L) "" else "s"}")
        if (ok > 0) append(" · $ok ok")
        if (slow > 0) append(" · $slow slow")
        if (timeout > 0) append(" · $timeout timeout")
        if (networkError > 0) append(" · $networkError network")
        if (serverError > 0) append(" · $serverError server")
        if (noData > 0) append(" · $noData no-data")
        if (maxDurationMs > 0) append(" · slowest ${maxDurationMs}ms")
    }
}
