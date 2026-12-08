package com.raddstream.app.data.probe

import com.raddstream.app.network.models.VipRemoteProbe

/**
 * The operator's device-prober config, as the app enforces it locally
 * (design §10.2). The server is the authority — the assignment endpoint
 * reads the live row fresh on every call — and this is only the hint the
 * app uses for when to ask and how much to do. It is read from the stored
 * remote-config snapshot the watcher maintains, never from constants in
 * the prober and never by calling the endpoint itself.
 *
 * Clamping rules (§10.2, app-side resolver — identical to the server's
 * `device_probes.resolve_probe_config`, so a phone and the panel agree
 * on what a bad value means): unknown frequency → `daily`; batch size
 * ≤ 0 or > 50 → 10; daily cap < 0 → 100, > 1000 → 1000 (0 stays 0: it
 * means "no probing"); re-check interval < 3600 → 3600, > 2592000 →
 * 2592000; unknown policy → `hot_first`; a malformed block → shipped
 * defaults. A bad value never crashes the prober.
 */
data class ProbeConfig(
    /** The kill switch. False stops assignments and reports, nothing else. */
    val enabled: Boolean = true,
    val frequency: ProbeFrequency = ProbeFrequency.DAILY,
    val batchSize: Int = DEFAULT_BATCH_SIZE,
    /** Max probe results per device per day; 0 means "no probing". */
    val dailyCap: Int = DEFAULT_DAILY_CAP,
    val assignPolicy: String = DEFAULT_ASSIGN_POLICY,
    val assignTarget: String = "",
    /** Seconds before a link may be checked again (server-enforced). */
    val minRecheckIntervalSeconds: Int = DEFAULT_MIN_RECHECK_INTERVAL_S,
) {
    companion object {
        const val DEFAULT_BATCH_SIZE = 10
        const val MAX_BATCH_SIZE = 50
        const val DEFAULT_DAILY_CAP = 100
        const val MAX_DAILY_CAP = 1000
        const val DEFAULT_MIN_RECHECK_INTERVAL_S = 86400
        const val MIN_RECHECK_INTERVAL_S = 3600
        const val MAX_RECHECK_INTERVAL_S = 2592000
        const val DEFAULT_ASSIGN_POLICY = "hot_first"

        val DEFAULT = ProbeConfig()

        /** The shipped defaults for a missing or malformed `probe` block. */
        fun resolve(raw: VipRemoteProbe?): ProbeConfig {
            if (raw == null) return DEFAULT
            val frequency = when (raw.frequency?.trim()) {
                ProbeFrequency.EVERY_SESSION.wire -> ProbeFrequency.EVERY_SESSION
                ProbeFrequency.WEEKLY.wire -> ProbeFrequency.WEEKLY
                ProbeFrequency.MONTHLY.wire -> ProbeFrequency.MONTHLY
                else -> ProbeFrequency.DAILY
            }
            val batchSize = raw.batchSize?.let {
                if (it <= 0 || it > MAX_BATCH_SIZE) DEFAULT_BATCH_SIZE else it
            } ?: DEFAULT_BATCH_SIZE
            val dailyCap = raw.dailyCap?.let {
                when {
                    it < 0 -> DEFAULT_DAILY_CAP
                    it > MAX_DAILY_CAP -> MAX_DAILY_CAP
                    else -> it
                }
            } ?: DEFAULT_DAILY_CAP
            val minRecheck = raw.minRecheckInterval?.let {
                it.coerceIn(MIN_RECHECK_INTERVAL_S, MAX_RECHECK_INTERVAL_S)
            } ?: DEFAULT_MIN_RECHECK_INTERVAL_S
            val policy = raw.assignPolicy?.trim()?.takeIf {
                it in ProbeConfigPolicies
            } ?: DEFAULT_ASSIGN_POLICY
            return ProbeConfig(
                enabled = raw.enabled ?: true,
                frequency = frequency,
                batchSize = batchSize,
                dailyCap = dailyCap,
                assignPolicy = policy,
                assignTarget = raw.assignTarget?.trim()?.take(128) ?: "",
                minRecheckIntervalSeconds = minRecheck,
            )
        }

        private val ProbeConfigPolicies = setOf(
            "hot_first", "oldest_first", "host", "site", "work",
        )
    }
}

/** How often the server hands this device new work (design §10.2). */
enum class ProbeFrequency(val wire: String, val windowMs: Long) {
    EVERY_SESSION("every_session", 0L),
    DAILY("daily", 24L * 60 * 60 * 1000),
    WEEKLY("weekly", 7L * 24 * 60 * 60 * 1000),
    MONTHLY("monthly", 30L * 24 * 60 * 60 * 1000),
}
