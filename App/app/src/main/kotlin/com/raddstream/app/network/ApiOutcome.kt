package com.raddstream.app.network

import com.raddstream.app.diagnostics.SLOW_API_MS
import retrofit2.HttpException

/**
 * Diagnostics overhaul (2026-11-29, Revyl retest build 2329): every API
 * call gets ONE outcome and ONE human cause, computed in exactly one
 * place — here — so the Problems tab, the Detail dead end and any future
 * caller can never disagree about what a failure was.
 *
 * The retest showed 30 slow/no-response calls with no usable cause
 * attached (GET /api/v1/related "no response in 8579ms", POST
 * /api/v2/enrich "no response in 8604ms / 15003ms") and two Detail
 * pages silently saying "No versions for this title yet". The old
 * recorder stored only the exception's simple class name, so a
 * SocketTimeoutException and a SocketException read as the same
 * unexplained "no response". This file is the fix: the outcome names
 * the class of failure, the cause names it in viewer words.
 *
 * Classification rules (pinned by ClientErrorsTest + the debug-side diagnostics tests):
 * - TIMEOUT: the server was reached but did not answer in time
 *   (SocketTimeoutException / TimeoutException). Never a generic error.
 * - NETWORK_ERROR: the request never got an answer — DNS did not resolve
 *   (UnknownHostException), the connection was refused (ConnectException),
 *   the socket broke mid-call (SocketException), TLS failed
 *   (SSLException), or any other IOException.
 * - SERVER_ERROR: an HTTP answer that is the server's fault — 5xx, 429
 *   (too many requests), or any other 4xx. The cause names the status.
 * - NO_DATA: the server answered but there is nothing to show — HTTP 404,
 *   or a 2xx with an empty body. Never an error: an empty answer is an
 *   answer, not a failure.
 * - SLOW: a successful (2xx/3xx, non-empty) answer slower than
 *   [SLOW_API_MS] (3,000 ms). Slow is an outcome of its own, not a
 *   severity footnote — the Problems tab ranks it and the Session tab
 *   counts it per endpoint.
 * - OK: everything else.
 *
 * Precedence: a thrown failure decides first; then the HTTP status
 * (server errors before emptiness — a 503 with an empty body is a
 * server error, not "no data"); then an empty body; then slowness.
 *
 * Cancellations are NOT classified here: a debounce cancel is not an
 * error, and the interceptor must filter CancellationException before
 * calling these functions (it does — see ApiProvider). A cancellation
 * that ever reaches the by-name path reads as a network error with its
 * own name in the cause, never silently as something else.
 *
 * Privacy: causes NEVER include the exception message — a message can
 * carry a host, a URL or a token ("Unable to resolve host …"). Only the
 * exception's simple class name and the HTTP status ever appear.
 */
enum class ApiOutcome {
    OK,
    SLOW,
    TIMEOUT,
    NETWORK_ERROR,
    SERVER_ERROR,
    NO_DATA,
}

/**
 * Classify one call from the live failure. The interceptor's path:
 * [failure] is the Throwable the chain threw (or null when a response
 * arrived), [status] the response code (or null when none arrived).
 */
fun classifyApiCall(
    status: Int?,
    failure: Throwable?,
    durationMs: Long,
    emptyBody: Boolean = false,
): ApiOutcome {
    if (failure is HttpException) {
        return classifyApiCallByName(status ?: failure.code(), "HttpException", durationMs, emptyBody)
    }
    return classifyApiCallByName(status, failure?.javaClass?.simpleName, durationMs, emptyBody)
}

/**
 * Classify one call from the failure's simple class name (what the
 * recorder stores). The recorder's path: it keeps only the name, never
 * the Throwable, so a stored event can still be classified without
 * ever holding an exception — and old call sites that pass neither an
 * outcome nor a failure still get a classification from status alone.
 */
fun classifyApiCallByName(
    status: Int?,
    failureName: String?,
    durationMs: Long,
    emptyBody: Boolean = false,
): ApiOutcome {
    if (failureName != null) {
        return when (failureName) {
            "SocketTimeoutException", "TimeoutException" -> ApiOutcome.TIMEOUT
            "UnknownHostException", "ConnectException", "SocketException",
            "SSLException", "SSLHandshakeException", "CertificateException",
            "IOException", "InterruptedIOException" -> ApiOutcome.NETWORK_ERROR
            "HttpException" -> when {
                status == null -> ApiOutcome.SERVER_ERROR
                status == 404 -> ApiOutcome.NO_DATA
                status >= 400 -> ApiOutcome.SERVER_ERROR
                else -> ApiOutcome.OK
            }
            else -> ApiOutcome.NETWORK_ERROR
        }
    }
    if (status == null) return ApiOutcome.NETWORK_ERROR
    if (status >= 500 || status == 429) return ApiOutcome.SERVER_ERROR
    if (status == 404) return ApiOutcome.NO_DATA
    if (status in 400..499) return ApiOutcome.SERVER_ERROR
    if (emptyBody) return ApiOutcome.NO_DATA
    if (durationMs > SLOW_API_MS) return ApiOutcome.SLOW
    return ApiOutcome.OK
}

/**
 * The short human cause for one call, or null when there is nothing to
 * explain (OK). The cause is viewer words, never the raw exception
 * message — see the file KDoc. A slow call's cause names how slow it
 * was, so the Problems row reads as attribution, not just a number.
 */
fun apiFailureCause(
    failure: Throwable?,
    status: Int?,
    durationMs: Long,
    emptyBody: Boolean = false,
): String? {
    if (failure is HttpException) {
        return apiFailureCauseByName("HttpException", status ?: failure.code(), durationMs, emptyBody)
    }
    return apiFailureCauseByName(failure?.javaClass?.simpleName, status, durationMs, emptyBody)
}

/** The by-name twin of [apiFailureCause], for the recorder's path. */
fun apiFailureCauseByName(
    failureName: String?,
    status: Int?,
    durationMs: Long,
    emptyBody: Boolean = false,
): String? {
    if (failureName != null) {
        return when (failureName) {
            "SocketTimeoutException", "TimeoutException" ->
                "timed out — the server took too long to answer"
            "UnknownHostException" ->
                "couldn't reach the server — the address didn't resolve"
            "ConnectException" ->
                "server didn't answer — the connection was refused"
            "SocketException" ->
                "connection broke mid-call"
            "SSLException", "SSLHandshakeException", "CertificateException" ->
                "secure connection failed"
            "IOException", "InterruptedIOException" ->
                "network failed"
            "HttpException" -> httpCause(status)
            else -> "request failed ($failureName)"
        }
    }
    if (status == null) return "no response from the server"
    if (status >= 500 || status == 429 || status in 400..499) return httpCause(status)
    if (emptyBody) return "server answered but sent no data"
    if (durationMs > SLOW_API_MS) return "slow — took ${durationMs}ms"
    return null
}

private fun httpCause(status: Int?): String? = when (status) {
    null -> "server error"
    404 -> "server has nothing for this (HTTP 404)"
    429 -> "server busy — too many requests (HTTP 429)"
    in 500..599 -> "server error (HTTP $status)"
    in 400..499 -> "server refused the request (HTTP $status)"
    else -> null
}

/**
 * The endpoint name for one call: method + path, query always dropped,
 * numeric and long opaque path segments replaced with `{id}` — a work id,
 * a post id, a stream handle. A token-bearing or media URL must already
 * have been dropped to `***REDACTED***` by the recorder before this
 * runs, so a path segment here can never be a credential; the `{id}`
 * rule is the second layer, so an id never lands in a Problems row or
 * a per-endpoint counter key either.
 */
fun apiEndpointName(method: String, path: String): String {
    if (path == "***REDACTED***") return "$method ***REDACTED***"
    val clean = path.substringBefore('?').trim().ifEmpty { "/" }
    val segments = clean.split('/').map { segment ->
        if (segment.all { it.isDigit() } && segment.isNotEmpty() || segment.length >= 32) "{id}"
        else segment
    }
    return "$method ${segments.joinToString("/")}"
}
