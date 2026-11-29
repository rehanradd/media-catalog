package com.raddstream.app.network

import com.raddstream.app.BuildConfig
import com.raddstream.app.diagnostics.DiagnosticsBus
import okhttp3.Interceptor
import kotlin.coroutines.cancellation.CancellationException

/**
 * The diagnostics timing interceptor (APP-13, review B-2 + U-1) — one
 * shared factory, so every OkHttp client in the app can carry the same
 * recording instead of only the catalog client.
 *
 * Returns null in release builds, so a release client never carries it
 * and no release call is ever recorded. In debug it measures with
 * `System.nanoTime()` around `chain.proceed` BEFORE any recording
 * happens (review R-2), so logging cannot push a borderline call over
 * the slow threshold; the `Date` header rides along for the server-clock
 * offset. A cancelled call records nothing: a debounce cancel is not an
 * error, and the Problems tab must not fill with them. The recording
 * itself lives behind [DiagnosticsBus] — a no-op in release.
 *
 * Every call also records its outcome ([ApiOutcome]) and its short human
 * cause ([apiFailureCause]), computed here from the live failure — a
 * timeout reads as a timeout, not as a bare "no response". A 2xx with an
 * empty body is NO_DATA, never an error. The empty-body peek reads at
 * most 2 KB of the response head ([isEmptyApiBody]) and never consumes
 * the body; the per-endpoint counters update in the recorder under its
 * own lock, with no disk I/O on this thread. It records structured
 * fields only — method, redacted path, status, duration — never headers
 * or bodies (a media URL is a bearer credential).
 *
 * Chunk 2 (2026-11-29, D-GAP-3): the catalog client is no longer the
 * only one — the resolve transport, the Mega clients, the download
 * service, the cache client and the subtitle fetch attach this same
 * interceptor, so "every API call" is true for them too. The discovery
 * probe cannot take an interceptor (raw HttpURLConnection) and records
 * its call by hand instead.
 */
fun diagnosticsTimingInterceptor(): Interceptor? {
    if (!BuildConfig.DEBUG) return null
    return Interceptor { chain ->
        val request = chain.request()
        val startedNs = System.nanoTime()
        try {
            val response = chain.proceed(request)
            val durationMs = (System.nanoTime() - startedNs) / 1_000_000
            val emptyBody = isEmptyApiBody(response)
            val outcome = classifyApiCall(
                response.code, null, durationMs, emptyBody,
            )
            DiagnosticsBus.recordApi(
                method = request.method,
                url = request.url.toString(),
                status = response.code,
                durationMs = durationMs,
                dateHeader = response.header("Date"),
                outcome = outcome,
                cause = apiFailureCause(
                    null, response.code, durationMs, emptyBody,
                ),
                emptyBody = emptyBody,
            )
            response
        } catch (failure: Exception) {
            if (failure is CancellationException) throw failure
            val durationMs = (System.nanoTime() - startedNs) / 1_000_000
            val outcome = classifyApiCall(null, failure, durationMs)
            DiagnosticsBus.recordApi(
                method = request.method,
                url = request.url.toString(),
                status = null,
                durationMs = durationMs,
                failure = failure::class.java.simpleName,
                outcome = outcome,
                cause = apiFailureCause(failure, null, durationMs),
            )
            throw failure
        }
    }
}
