package com.raddstream.app.data.probe

/**
 * The probe outcome classifier — pure, no Android, no network
 * (design §1, mirroring the server prober `Fast_Fetch/link_health.py`
 * and the link-state vocabulary in `Fast_Fetch/link_state.py`).
 *
 * The rules, in order:
 *
 * - A transport failure earns no verdict beyond its stable code: a
 *   timeout is never "dead", a DNS failure is hard, a TLS failure is
 *   transport. The code is one stable word, never free text.
 * - 404 / 410 / 451 (and any other 4xx) is a hard failure; 5xx is flaky.
 *   401 / 403 / 429 are NEUTRAL — throttle or an expired signature,
 *   never "dead" by themselves. The sample still carries its
 *   `http_<status>` code so the server can apply its own neutrality rule
 *   (`serve_verify.record_probe_failure`); the app must not invent a
 *   verdict the server would have to undo.
 * - Parking-page markers in the first 4 KB make it `parked`, never dead
 *   (the same `PARKED_BODY_MARKERS` list as `link_state.py`).
 * - A 2xx with a video MIME (or a `Content-Range` naming the full file)
 *   is a success; a 2xx HTML body is `not_media`; a 2xx empty body is
 *   `empty_body`.
 * - `file_size_bytes` is banked only when the response names a full file
 *   size >= [MIN_PLAUSIBLE_FILE_BYTES]; a Range slice length is never
 *   banked as a file size.
 *
 * KNOWN GAP (flagged for the server lane, not fixed here — no
 * `Fast_Fetch` changes in this task): the server's
 * `device_probes.normalize_probe_result` drops any `error` outside
 * `link_health._STABLE_ERROR_CODES`, and `parked` is not in that set —
 * so a parked report arrives at the fold with its error blanked. The
 * row still carries `ok=false` + an HTML content type, so the evidence
 * is not lost, but the parked distinction needs `parked` added to the
 * server's stable vocabulary before the fold can treat it as a
 * migration instead of a failure.
 */

/** A banked size below this is a slice length, not a file size. */
const val MIN_PLAUSIBLE_FILE_BYTES: Long = 1_048_576L

/** The one Range slice the engine ever fetches: `bytes=0-8191`. */
const val PROBE_RANGE_BYTES: Int = 8192

/** Bytes of a fetched body examined for parking markers (server reads the first 4096). */
const val PARKED_MARKER_BYTES: Int = 4096

/**
 * Markers that prove a fetched body is a domain-parking page — copied
 * verbatim from `Fast_Fetch/link_state.py::PARKED_BODY_MARKERS`.
 * Cloudflare-challenge markers are deliberately NOT here: a challenge
 * is "blocked", never "parked".
 */
val PARKED_BODY_MARKERS: List<String> = listOf(
    "domain for sale", "buy this domain", "this domain is parked",
    "parked domain", "sedo", "afternic", "dan.com", "hugedomains",
    "bodis", "parkingcrew", "is for sale", "domain parking",
    "this domain has expired", "domain expired",
)

/** The closed error vocabulary a probe result may carry (server `link_health`). */
val STABLE_ERROR_CODES: Set<String> = setOf(
    "timeout", "dns", "tls", "conn_reset", "conn_error",
    "redirect_loop", "redirect_limit", "empty_body", "not_media",
    "head_unsupported", "parked",
)

/** True when [code] is one of the stable probe codes (or `http_<status>`). */
fun isStableErrorCode(code: String): Boolean {
    if (code in STABLE_ERROR_CODES) return true
    if (code.startsWith("http_") && code.removePrefix("http_").all { it.isDigit() }) return true
    return code.startsWith("conn_error:")
}

/** Everything the classifier needs, however the engine obtained it. */
data class ProbeObservation(
    /** Final HTTP status (0 when the request never got an answer). */
    val httpStatus: Int = 0,
    val contentType: String? = null,
    /** Full file length when the response names one (Content-Length on a 200, or a Content-Range total). */
    val fullFileSize: Long? = null,
    /** The total file size named by a `Content-Range: bytes 0-8191/<total>` header, if any. */
    val rangeTotal: Long? = null,
    /** True when the response carried `Accept-Ranges: bytes`. */
    val acceptsRanges: Boolean = false,
    /** True when the response carried an `Access-Control-Allow-Origin` header. */
    val corsOpen: Boolean = false,
    /** First bytes of a fetched Range body, if one was fetched (HEAD-only probes pass null). */
    val bodyHead: ByteArray? = null,
    /** Bytes actually read from a Range body (0 when no body was fetched or it was empty). */
    val bodyBytesRead: Long = 0L,
    /** Stable transport code when the request never got an answer, else null. */
    val transportError: String? = null,
) {
    override fun equals(other: Any?): Boolean {
        if (this === other) return true
        if (other !is ProbeObservation) return false
        return httpStatus == other.httpStatus &&
            contentType == other.contentType &&
            fullFileSize == other.fullFileSize &&
            rangeTotal == other.rangeTotal &&
            acceptsRanges == other.acceptsRanges &&
            corsOpen == other.corsOpen &&
            (bodyHead contentEquals other.bodyHead) &&
            bodyBytesRead == other.bodyBytesRead &&
            transportError == other.transportError
    }

    override fun hashCode(): Int {
        var result = httpStatus
        result = 31 * result + (contentType?.hashCode() ?: 0)
        result = 31 * result + (fullFileSize?.hashCode() ?: 0)
        result = 31 * result + (rangeTotal?.hashCode() ?: 0)
        result = 31 * result + acceptsRanges.hashCode()
        result = 31 * result + corsOpen.hashCode()
        result = 31 * result + (bodyHead?.contentHashCode() ?: 0)
        result = 31 * result + bodyBytesRead.hashCode()
        result = 31 * result + (transportError?.hashCode() ?: 0)
        return result
    }
}

data class ProbeVerdict(
    val ok: Boolean,
    val streamable: Boolean,
    val downloadable: Boolean,
    val resumable: Boolean,
    val corsOpen: Boolean,
    /** `hls` | `dash` | `progressive` | `html_page` | `""` (unmeasured). */
    val protocol: String,
    val httpStatus: Int,
    /** One stable code, or `""` when the probe succeeded or the status speaks for itself. */
    val error: String,
    /** Banked only when >= [MIN_PLAUSIBLE_FILE_BYTES], else 0. */
    val sizeBytes: Long,
)

/** The parking marker in the first 4 KB of [body], or null. */
fun parkedMarkerIn(body: ByteArray?): String? {
    if (body == null) return null
    val text = String(body.copyOf(minOf(body.size, PARKED_MARKER_BYTES)), Charsets.UTF_8).lowercase()
    return PARKED_BODY_MARKERS.firstOrNull { it in text }
}

private fun isVideoMime(mime: String?): Boolean =
    mime?.lowercase()?.startsWith("video/") == true

private fun isHlsMime(mime: String?): Boolean {
    val lower = mime?.lowercase() ?: return false
    return "mpegurl" in lower
}

private fun isDashMime(mime: String?): Boolean {
    val lower = mime?.lowercase() ?: return false
    return "dash+xml" in lower || lower.endsWith(".mpd")
}

private fun isHtmlMime(mime: String?): Boolean {
    val lower = mime?.lowercase() ?: return false
    return lower.startsWith("text/html") || "application/xhtml+xml" in lower
}

/**
 * Classify one probe observation. Pure: the same input always yields the
 * same verdict, which is what the unit tests pin.
 */
fun classifyProbe(observation: ProbeObservation): ProbeVerdict {
    val sizeBytes = observation.fullFileSize
        ?.takeIf { it >= MIN_PLAUSIBLE_FILE_BYTES } ?: 0L
    val resumable = observation.acceptsRanges

    observation.transportError?.let { code ->
        return ProbeVerdict(
            ok = false, streamable = false, downloadable = false,
            resumable = false, corsOpen = false, protocol = "",
            httpStatus = 0, error = code, sizeBytes = 0L,
        )
    }

    val status = observation.httpStatus
    if (status !in 200..299) {
        // 401/403/429 are neutral by rule, but the sample still names its
        // status: the server, not the phone, owns the neutrality decision.
        return ProbeVerdict(
            ok = false, streamable = false, downloadable = false,
            resumable = false, corsOpen = observation.corsOpen, protocol = "",
            httpStatus = status, error = "http_$status", sizeBytes = sizeBytes,
        )
    }

    // 2xx: a parking page is parked, never dead — checked before any
    // media verdict, because a parked page answers 200 with HTML.
    if (parkedMarkerIn(observation.bodyHead) != null) {
        return ProbeVerdict(
            ok = false, streamable = false, downloadable = false,
            resumable = false, corsOpen = observation.corsOpen,
            protocol = "html_page", httpStatus = status, error = "parked",
            sizeBytes = 0L,
        )
    }

    val mime = observation.contentType?.substringBefore(';')?.trim()
    // HTML is never media, even when the response also names a range:
    // a file server does not serve a video as text/html.
    if (isHtmlMime(mime)) {
        return ProbeVerdict(
            ok = false, streamable = false, downloadable = false,
            resumable = false, corsOpen = observation.corsOpen,
            protocol = "html_page", httpStatus = status, error = "not_media",
            sizeBytes = 0L,
        )
    }
    val protocol = when {
        isHlsMime(mime) -> "hls"
        isDashMime(mime) -> "dash"
        isVideoMime(mime) -> "progressive"
        else -> ""
    }
    // Success needs a video MIME (or an HLS/DASH playlist MIME) — or a
    // Content-Range naming the full file, which is what a Range GET on a
    // real file carries. A 2xx with no bytes at all is an empty body.
    if (isVideoMime(mime) || isHlsMime(mime) || isDashMime(mime) ||
        observation.rangeTotal != null
    ) {
        return ProbeVerdict(
            ok = true, streamable = true, downloadable = true,
            resumable = resumable, corsOpen = observation.corsOpen,
            protocol = protocol.ifBlank { "progressive" },
            httpStatus = status, error = "", sizeBytes = sizeBytes,
        )
    }
    if (observation.bodyBytesRead == 0L) {
        return ProbeVerdict(
            ok = false, streamable = false, downloadable = false,
            resumable = false, corsOpen = observation.corsOpen, protocol = "",
            httpStatus = status, error = "empty_body", sizeBytes = 0L,
        )
    }
    return ProbeVerdict(
        ok = false, streamable = false, downloadable = false,
        resumable = false, corsOpen = observation.corsOpen, protocol = "",
        httpStatus = status, error = "not_media", sizeBytes = 0L,
    )
}
