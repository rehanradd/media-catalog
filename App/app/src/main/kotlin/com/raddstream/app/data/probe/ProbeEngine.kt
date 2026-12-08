package com.raddstream.app.data.probe

import com.raddstream.app.brand.Brand
import com.raddstream.app.network.models.ProbeReportResult
import com.raddstream.app.network.streamRedirectUrl
import java.io.IOException
import java.io.InterruptedIOException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.util.concurrent.TimeUnit
import javax.inject.Inject
import javax.inject.Singleton
import javax.net.ssl.SSLException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import java.net.ProtocolException
import okhttp3.Request
import okhttp3.Response

/**
 * The device prober's measuring half (design §1): HEAD first, and if the
 * host does not support HEAD, ONE Range GET `bytes=0-8191` and stop.
 * Never a full download, never ExoPlayer as the prober. 10 s per probe.
 *
 * WHAT IT PROBES — read this before "fixing" it: the assignment hands
 * out `stream_id` handles only, never a raw catalog URL (design §11.2:
 * a report carries handles, never URLs, and a device must never be a
 * generic fetch oracle). So the engine probes the handle through the
 * app's OWN stream redirector (`/api/v1/stream?id=<handle>`), letting
 * OkHttp follow the server's 302 to the host — the same path a viewer
 * pressing Play takes, and the only address this app ever legitimately
 * builds for a link. The verdict is read off the FINAL hop (the host's
 * answer), not the redirector's: a 404/410 from the host is a hard
 * failure of the link, a 302 to a dead host is the host's failure, and a
 * resolve failure at the redirector itself (the server answering 404
 * for the handle) is a hard failure of the handle as served.
 *
 * The cost of probing through the redirector is one server-side resolve
 * per probe. That is the price of assignment-only probing with the live
 * server: the batches are small (default 10) and the caps are
 * server-enforced, so it stays background noise — and if the server ever
 * publishes a direct probe URL on the assignment, this is the one place
 * that changes.
 */
interface ProbeProber {
    suspend fun probe(baseUrl: String, streamId: String, deviceForm: String): ProbeReportResult
}

@Singleton
class ProbeEngine @Inject constructor() : ProbeProber {

    /** Built here, not borrowed from the Retrofit client: a probe is a raw
     * HEAD/Range against a redirect chain, not a JSON call, and it needs
     * its own 10 s budgets (the catalog client's 15 s reads and disk
     * cache are the wrong shape for it). No cache, no interceptors. */
    private val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(PROBE_TIMEOUT_SECONDS, TimeUnit.SECONDS)
        .readTimeout(PROBE_TIMEOUT_SECONDS, TimeUnit.SECONDS)
        .writeTimeout(PROBE_TIMEOUT_SECONDS, TimeUnit.SECONDS)
        .followRedirects(true)
        .followSslRedirects(true)
        .cache(null)
        .build()

    override suspend fun probe(baseUrl: String, streamId: String, deviceForm: String): ProbeReportResult =
        withContext(Dispatchers.IO) {
            probeInternal(
                url = streamRedirectUrl(baseUrl, streamId),
                streamId = streamId,
                deviceForm = deviceForm,
                appVersion = Brand.versionName,
                nowEpochSeconds = { System.currentTimeMillis() / 1000.0 },
            )
        }

    /**
     * The probe itself, split from [probe] so tests can drive it against a
     * local URL without the redirector: [url] is the address to knock on,
     * [execute] performs one request (HEAD or Range GET) and returns the
     * raw answer. Production passes the real OkHttp call.
     */
    internal suspend fun probeInternal(
        url: String,
        streamId: String,
        deviceForm: String,
        appVersion: String,
        nowEpochSeconds: () -> Double,
        execute: (Request) -> RawProbeResponse = { request -> executeOnce(request) },
    ): ProbeReportResult {
        val checkedAt = nowEpochSeconds()
        val headRequest = Request.Builder()
            .url(url)
            .head()
            .header("User-Agent", Brand.userAgent)
            .header("Accept", "*/*")
            .build()
        val head = try {
            execute(headRequest)
        } catch (e: IOException) {
            return transportResult(streamId, e, checkedAt, appVersion, deviceForm)
        }
        head.use {
            // HEAD unsupported (405/501) is the one case that earns a
            // second request: a single Range GET. Any other HEAD answer is
            // classified as it stands — a 404 from HEAD is a hard failure,
            // not a reason to spend a second knock.
            if (it.code == 405 || it.code == 501) {
                return rangeGet(url, streamId, checkedAt, appVersion, deviceForm, execute)
            }
            if (it.isSuccessful) {
                val mime = it.contentType
                if (mime.isVideoMime() || mime.isHlsMime() || mime.isDashMime()) {
                    return verdictResult(
                        streamId, checkedAt, appVersion, deviceForm,
                        classifyProbe(
                            ProbeObservation(
                                httpStatus = it.code,
                                contentType = mime,
                                fullFileSize = it.contentLengthOrNull(),
                                acceptsRanges = it.acceptsRanges,
                                corsOpen = it.corsOpen,
                            ),
                        ),
                        latencyMs = it.latencyMs, speedMbps = 0.0, contentType = mime,
                    )
                }
                if (mime.isHtmlMime()) {
                    return verdictResult(
                        streamId, checkedAt, appVersion, deviceForm,
                        classifyProbe(
                            ProbeObservation(
                                httpStatus = it.code,
                                contentType = mime,
                                acceptsRanges = it.acceptsRanges,
                                corsOpen = it.corsOpen,
                            ),
                        ),
                        latencyMs = it.latencyMs, speedMbps = 0.0, contentType = mime,
                    )
                }
                // Unknown content type on HEAD: sniff it with the Range GET.
                return rangeGet(url, streamId, checkedAt, appVersion, deviceForm, execute)
            }
            return verdictResult(
                streamId, checkedAt, appVersion, deviceForm,
                classifyProbe(
                    ProbeObservation(
                        httpStatus = it.code,
                        contentType = it.contentType,
                        fullFileSize = it.contentLengthOrNull(),
                        acceptsRanges = it.acceptsRanges,
                        corsOpen = it.corsOpen,
                    ),
                ),
                latencyMs = it.latencyMs, speedMbps = 0.0, contentType = it.contentType,
            )
        }
    }

    private suspend fun rangeGet(
        url: String,
        streamId: String,
        checkedAt: Double,
        appVersion: String,
        deviceForm: String,
        execute: (Request) -> RawProbeResponse,
    ): ProbeReportResult {
        val request = Request.Builder()
            .url(url)
            .header("Range", "bytes=0-${PROBE_RANGE_BYTES - 1}")
            .header("User-Agent", Brand.userAgent)
            .header("Accept", "*/*")
            .build()
        val response = try {
            execute(request)
        } catch (e: IOException) {
            return transportResult(streamId, e, checkedAt, appVersion, deviceForm)
        }
        return response.use {
            val startedNanos = System.nanoTime()
            val bytes = it.readUpTo(PROBE_RANGE_BYTES)
            val sliceSeconds = maxOf((System.nanoTime() - startedNanos) / 1e9, 0.001)
            val speedMbps = bytes.size * 8.0 / 1e6 / sliceSeconds
            val mime = it.contentType
            verdictResult(
                streamId, checkedAt, appVersion, deviceForm,
                classifyProbe(
                    ProbeObservation(
                        httpStatus = it.code,
                        contentType = mime,
                        fullFileSize = it.rangeTotal ?: it.contentLengthOrNull(),
                        rangeTotal = it.rangeTotal,
                        acceptsRanges = it.acceptsRanges,
                        corsOpen = it.corsOpen,
                        bodyHead = bytes.copyOf(minOf(bytes.size, PARKED_MARKER_BYTES)),
                        bodyBytesRead = bytes.size.toLong(),
                    ),
                ),
                latencyMs = it.latencyMs, speedMbps = speedMbps, contentType = mime,
            )
        }
    }

    private fun transportResult(
        streamId: String,
        error: IOException,
        checkedAt: Double,
        appVersion: String,
        deviceForm: String,
    ): ProbeReportResult {
        val code = mapTransportError(error)
        return verdictResult(
            streamId, checkedAt, appVersion, deviceForm,
            classifyProbe(ProbeObservation(transportError = code)),
            latencyMs = 0L, speedMbps = 0.0, contentType = "",
        )
    }

    private fun verdictResult(
        streamId: String,
        checkedAt: Double,
        appVersion: String,
        deviceForm: String,
        verdict: ProbeVerdict,
        latencyMs: Long,
        speedMbps: Double,
        contentType: String?,
    ): ProbeReportResult = ProbeReportResult(
        streamId = streamId,
        ok = verdict.ok,
        httpStatus = verdict.httpStatus,
        protocol = verdict.protocol,
        contentType = (contentType ?: "").take(128),
        sizeBytes = verdict.sizeBytes,
        latencyMs = latencyMs,
        speedMbps = speedMbps,
        acceptsRanges = verdict.resumable,
        resumable = verdict.resumable,
        corsOpen = verdict.corsOpen,
        streamable = verdict.streamable,
        downloadable = verdict.downloadable,
        error = verdict.error,
        checkedAt = checkedAt,
        appVersion = appVersion.take(64),
        deviceForm = deviceForm,
    )

    private fun executeOnce(request: Request): RawProbeResponse {
        val startedNanos = System.nanoTime()
        val response = client.newCall(request).execute()
        val latencyMs = maxOf((System.nanoTime() - startedNanos) / 1_000_000, 0L)
        return RawProbeResponse(response, latencyMs)
    }

    companion object {
        /** Per-probe timeout, seconds (design §1 — shorter than the server's). */
        const val PROBE_TIMEOUT_SECONDS: Long = 10

        /** One transport failure → one stable code, never free text. */
        fun mapTransportError(error: IOException): String = when (error) {
            is SocketTimeoutException -> "timeout"
            is InterruptedIOException -> "timeout"
            is UnknownHostException -> "dns"
            is SSLException -> "tls"
            is ProtocolException -> if ("follow-up" in (error.message ?: "")) "redirect_limit" else "conn_error"
            else -> {
                val message = error.message?.lowercase() ?: ""
                when {
                    "connection reset" in message -> "conn_reset"
                    "too many redirects" in message || "too many follow-up" in message -> "redirect_limit"
                    "redirect loop" in message -> "redirect_loop"
                    else -> "conn_error"
                }
            }
        }

        private fun String?.isVideoMime(): Boolean =
            this?.lowercase()?.startsWith("video/") == true

        private fun String?.isHlsMime(): Boolean =
            this?.lowercase()?.contains("mpegurl") == true

        private fun String?.isDashMime(): Boolean {
            val lower = this?.lowercase() ?: return false
            return "dash+xml" in lower || lower.endsWith(".mpd")
        }

        private fun String?.isHtmlMime(): Boolean {
            val lower = this?.lowercase() ?: return false
            return lower.startsWith("text/html") || "application/xhtml+xml" in lower
        }
    }
}

/**
 * The engine's view of one raw HTTP answer: status, headers, latency to
 * first headers, and a bounded body read. Kept separate from OkHttp so
 * tests can answer probes without a socket.
 */
class RawProbeResponse(
    private val response: Response,
    /** Milliseconds until the response headers arrived. */
    val latencyMs: Long,
) : AutoCloseable {
    val code: Int get() = response.code
    val isSuccessful: Boolean get() = response.isSuccessful
    val contentType: String? get() = response.header("Content-Type")?.substringBefore(';')?.trim()
    val acceptsRanges: Boolean
        get() = response.header("Accept-Ranges")?.lowercase()?.contains("bytes") == true
    val corsOpen: Boolean get() = response.header("Access-Control-Allow-Origin") != null

    /** Content-Length as a full file size, when the header names one. */
    fun contentLengthOrNull(): Long? {
        val raw = response.header("Content-Length")?.trim()?.toLongOrNull() ?: return null
        return raw.takeIf { it > 0 }
    }

    /** The total file size named by `Content-Range: bytes 0-8191/<total>`, if any. */
    val rangeTotal: Long?
        get() {
            val header = response.header("Content-Range") ?: return null
            val total = header.substringAfter('/', "").trim()
            return total.toLongOrNull()?.takeIf { it > 0 }
        }

    /** Read at most [maxBytes] of the body, then close it. Never a full download. */
    fun readUpTo(maxBytes: Int): ByteArray {
        val body = response.body ?: return ByteArray(0)
        val buffer = ByteArray(maxBytes)
        var read = 0
        body.byteStream().use { stream ->
            while (read < maxBytes) {
                val n = stream.read(buffer, read, maxBytes - read)
                if (n <= 0) break
                read += n
            }
        }
        return buffer.copyOf(read)
    }

    override fun close() = response.close()
}
