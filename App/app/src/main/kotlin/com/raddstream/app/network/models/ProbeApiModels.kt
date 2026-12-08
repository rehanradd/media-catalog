package com.raddstream.app.network.models

import com.google.gson.annotations.SerializedName

/**
 * Device-probe wire shapes (design `device-probe-ranking-design-20261208.md`
 * §2 / §10.4). The server half is already live (`Fast_Fetch/device_probes.py`,
 * `Fast_Fetch/api_v2.py::route_probes_assign` / `route_probes_report`).
 *
 * Two facts about the live contract, read off the server code rather than
 * the design's prose:
 *
 * - Assign hands out `stream_id` handles ONLY — no URL, no `cat_links` id
 *   (the handles are minted per call and are useless without the server's
 *   redirector). The phone therefore probes the handle through its own
 *   stream redirector (`ApiProvider.streamRedirectUrl`), following the
 *   302 to the host, and never sees a raw catalog URL. See
 *   [com.raddstream.app.data.probe.ProbeEngine].
 * - The report body carries NO token hash: the token travels as the
 *   `X-Device-Token` header and the server stores only its SHA-256 hash.
 *   The body is `{app_version, results: [...]}`; `app_version` here is
 *   the fallback for a result that carries none of its own.
 */

/** One leased link from `GET /api/v2/probes/assign`. */
data class ProbeAssignment(
    @SerializedName("stream_id")
    val streamId: String = "",
    /** Lease length in seconds — a server constant, 900 (§10.4). */
    @SerializedName("lease_seconds")
    val leaseSeconds: Long = 0L,
    /** Epoch seconds when this lease expires; reporting after it is dropped. */
    @SerializedName("expires_at")
    val expiresAt: Double = 0.0,
)

/** `GET /api/v2/probes/assign` — an empty list is "no work yet", not an error. */
data class ProbeAssignResponse(
    val ok: Boolean = false,
    @SerializedName("probe_enabled")
    val probeEnabled: Boolean = false,
    val assignments: List<ProbeAssignment> = emptyList(),
    @SerializedName("batch_size")
    val batchSize: Int = 0,
    val policy: String = "",
    /** Seconds until the frequency window re-opens, when the server throttled us. */
    @SerializedName("retry_after_seconds")
    val retryAfterSeconds: Long? = null,
)

/**
 * One probe result, in exactly the shape the server's
 * `device_probes.normalize_probe_result` accepts — the `ProbeResult`
 * fields of the design §1, nothing else. No personal data: no account,
 * no phone number, no location, no IP, no browsing or playback history.
 * `error` is one stable code only (see
 * [com.raddstream.app.data.probe.ProbeOutcome]); free text is dropped
 * server-side, so none is ever sent.
 */
data class ProbeReportResult(
    @SerializedName("stream_id")
    val streamId: String,
    val ok: Boolean,
    @SerializedName("http_status")
    val httpStatus: Int = 0,
    /** `hls` | `dash` | `progressive` | `html_page` | `""` (unmeasured). */
    val protocol: String = "",
    @SerializedName("content_type")
    val contentType: String = "",
    /** Full file size, banked only when >= 1 MB — a Range slice length is never a file size. */
    @SerializedName("size_bytes")
    val sizeBytes: Long = 0L,
    @SerializedName("latency_ms")
    val latencyMs: Long = 0L,
    /** Measured over the 8 KB slice only — a rough speed, never a speed test. */
    @SerializedName("speed_mbps")
    val speedMbps: Double = 0.0,
    @SerializedName("accepts_ranges")
    val acceptsRanges: Boolean = false,
    val resumable: Boolean = false,
    @SerializedName("cors_open")
    val corsOpen: Boolean = false,
    val streamable: Boolean = false,
    val downloadable: Boolean = false,
    /** One stable code (`timeout`, `dns`, `http_404`, `not_media`, …) or `""`. */
    val error: String = "",
    /** Epoch seconds. */
    @SerializedName("checked_at")
    val checkedAt: Double = 0.0,
    @SerializedName("app_version")
    val appVersion: String = "",
    /** Coarse device class only: `phone` | `tablet`. */
    @SerializedName("device_form")
    val deviceForm: String = "phone",
)

/**
 * `POST /api/v2/probes/report` — ONE call per batch, never one call per
 * check (owner hard rule, 01:55 PKT 8 Dec). At most 100 results per batch,
 * at most 1 batch / 5 minutes, at most `probe_daily_cap` results / day —
 * the server answers 429 + `Retry-After` past any of them.
 */
data class ProbeReportRequest(
    @SerializedName("app_version")
    val appVersion: String = "",
    val results: List<ProbeReportResult> = emptyList(),
)

/** The report answer: `accepted` is what the server stored, `dropped` what it refused. */
data class ProbeReportResponse(
    val ok: Boolean = false,
    val accepted: Int = 0,
    val dropped: Int = 0,
    @SerializedName("dropped_reasons")
    val droppedReasons: Map<String, Int> = emptyMap(),
    val stored: Int = 0,
)
