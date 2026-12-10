package com.raddstream.app.network.models

import com.google.gson.annotations.SerializedName

/**
 * Hybrid recipe engine — wire models (spec `hybrid-recipe-wire-spec-20261210.md` v1).
 *
 * A recipe is DATA, not code: the server sends ranked steps, the app's
 * generic engine executes them and mints the fresh file URL at play time.
 * The app knows no host names, no per-site logic, no secrets — and no
 * file URL ever arrives in a /play response; a recipe that embeds one is
 * a server bug the app rejects ([WireRecipe.validate]).
 *
 * All fields are nullable/defaulted so a partial server payload never
 * crashes the player — an unknown wire value decodes to a safe default,
 * exactly like the rest of V2Wire.kt.
 */

/** One generic step of a recipe — the whole engine is these four types. */
data class WireRecipeStep(
    val step: Int = 0,
    val type: String? = null,
    val url: String? = null,
    val method: String? = null,
    @SerializedName("follow_redirects")
    val followRedirects: Boolean? = null,
    val fields: Map<String, String>? = null,
    val from: String? = null,
    val pattern: String? = null,
    val out: String? = null,
    val ms: Long? = null,
    @SerializedName("expect_status")
    val expectStatus: List<Int>? = null,
)

/**
 * One ranked recipe for one band. `host` is a human label for logs/UI
 * only — the engine never branches on it.
 */
data class WireRecipe(
    @SerializedName("recipe_id")
    val recipeId: String? = null,
    @SerializedName("recipe_version")
    val recipeVersion: Int? = null,
    val rank: Int? = null,
    val host: String? = null,
    val band: String? = null,
    @SerializedName("proven_at")
    val provenAt: Long? = null,
    @SerializedName("recipe_ttl_seconds")
    val recipeTtlSeconds: Long? = null,
    @SerializedName("mint_ttl_seconds")
    val mintTtlSeconds: Long? = null,
    @SerializedName("max_attempts")
    val maxAttempts: Int? = null,
    @SerializedName("resume_supported")
    val resumeSupported: Boolean? = null,
    val headers: Map<String, String> = emptyMap(),
    val steps: List<WireRecipeStep> = emptyList(),
) {
    /**
     * Structural validation, pure so a unit test pins it without a device.
     * Returns the reason the recipe is invalid, or null when it is usable.
     * A failure here is reported as `invalid_recipe` (failed_step 0) —
     * never executed, never retried.
     */
    fun validate(): String? {
        if (recipeId.isNullOrBlank()) return "missing recipe_id"
        if (recipeVersion != RECIPE_WIRE_VERSION) return "unsupported recipe_version $recipeVersion"
        if (steps.isEmpty()) return "no steps"
        if (steps.size > MAX_RECIPE_STEPS) return "too many steps (${steps.size})"
        if (provenAt == null || provenAt < 0) return "missing proven_at"
        if (recipeTtlSeconds == null || recipeTtlSeconds <= 0) return "missing recipe_ttl_seconds"
        if (mintTtlSeconds == null || mintTtlSeconds <= 0) return "missing mint_ttl_seconds"
        if ((maxAttempts ?: 1) !in 1..MAX_RECIPE_ATTEMPTS) return "max_attempts out of range"
        // Headers may never carry a secret: no Cookie, no Authorization —
        // ever — and nothing the shared sanitiser already forbids (Host,
        // Range, hop-by-hop framing). A recipe that needs a cookie to mint
        // is a server bug, not a step the app can run.
        for ((name, _) in headers) {
            val lower = name.trim().lowercase()
            if (lower == "cookie" || lower == "authorization") {
                return "forbidden header $name"
            }
        }
        var delayCount = 0
        var delayTotalMs = 0L
        for ((index, s) in steps.withIndex()) {
            val n = index + 1
            when (s.type?.trim()?.lowercase()) {
                "get" -> {
                    if (s.url.isNullOrBlank()) return "step $n: get without url"
                    val method = (s.method ?: "GET").uppercase()
                    if (method != "GET" && method != "HEAD") return "step $n: bad method $method"
                    if (s.out.isNullOrBlank()) return "step $n: get without out"
                    embeddedFileUrlReason(s.url)?.let { return "step $n: $it" }
                }
                "post" -> {
                    if (s.url.isNullOrBlank()) return "step $n: post without url"
                    if (s.out.isNullOrBlank()) return "step $n: post without out"
                    embeddedFileUrlReason(s.url)?.let { return "step $n: $it" }
                }
                "extract" -> {
                    if (s.from.isNullOrBlank()) return "step $n: extract without from"
                    if (s.pattern.isNullOrBlank()) return "step $n: extract without pattern"
                    if (s.out.isNullOrBlank()) return "step $n: extract without out"
                    if (!isExtractSource(s.from)) return "step $n: bad extract source ${s.from}"
                    try {
                        Regex(s.pattern)
                    } catch (_: Exception) {
                        return "step $n: bad regex"
                    }
                }
                "delay" -> {
                    delayCount++
                    val ms = s.ms ?: return "step $n: delay without ms"
                    if (ms <= 0 || ms > MAX_DELAY_MS) return "step $n: delay out of range"
                    delayTotalMs += ms
                }
                else -> return "step $n: unknown type ${s.type}"
            }
        }
        if (delayCount > MAX_DELAY_STEPS) return "too many delay steps"
        if (delayTotalMs > MAX_TOTAL_DELAY_MS) return "total delay too long"
        return null
    }

    /**
     * Stale check against the server's clock (`server_time` from /play —
     * the device clock is never trusted for this). A stale recipe is
     * skipped, never executed, and reported as `stale`.
     */
    fun isStale(serverTimeSeconds: Long): Boolean {
        val ttl = recipeTtlSeconds ?: return true
        val proven = provenAt ?: return true
        return serverTimeSeconds - proven > ttl
    }

    companion object {
        /** The only wire-format version this engine understands. */
        const val RECIPE_WIRE_VERSION: Int = 1

        /** Spec §1: max 6 steps per recipe, max 1 delay, max 10 s total delay. */
        const val MAX_RECIPE_STEPS: Int = 6
        const val MAX_DELAY_STEPS: Int = 1
        const val MAX_DELAY_MS: Long = 10_000L
        const val MAX_TOTAL_DELAY_MS: Long = 10_000L

        /** Spec §1: max 2 attempts of one recipe before the next rank. */
        const val MAX_RECIPE_ATTEMPTS: Int = 2

        /** Spec §2: max 3 recipes per /play response. */
        const val MAX_RECIPES_PER_RESPONSE: Int = 3

        /**
         * A literal (variable-free) step URL that IS a media file is a
         * pre-minted file URL smuggled into the recipe — a server bug.
         * The probe step (`GET ${file_url}`) is exempt because it carries
         * a variable, never a literal. This is a heuristic guard, not a
         * proof: a bridge page that happens to end in `.mp4` would trip
         * it, and that is the safe direction to fail in.
         */
        fun embeddedFileUrlReason(url: String): String? {
            if ("\${" in url) return null
            val path = url.substringBefore('?').substringBefore('#').lowercase()
            val mediaSuffixes = listOf(".mp4", ".mkv", ".m3u8", ".mpd", ".ts", ".webm", ".mov", ".avi")
            return if (mediaSuffixes.any { path.endsWith(it) }) {
                "embedded file url"
            } else {
                null
            }
        }

        /** `<var>.body` or `<var>.headers.<Name>` — the only extract sources. */
        fun isExtractSource(from: String): Boolean {
            val parts = from.split('.')
            if (parts.size < 2 || parts[0].isBlank()) return false
            return parts[1] == "body" || (parts[1] == "headers" && parts.size >= 3)
        }
    }
}

/**
 * One failure/play report back to the server (spec §3). Ids and error
 * classes only — never a raw URL, header, or token value, so a report
 * can never leak a secret.
 */
data class WireRecipeReport(
    @SerializedName("device_id")
    val deviceId: String? = null,
    @SerializedName("app_version")
    val appVersion: String? = null,
    @SerializedName("recipe_id")
    val recipeId: String? = null,
    @SerializedName("release_id")
    val releaseId: Long? = null,
    val band: String? = null,
    val outcome: String? = null,
    @SerializedName("error_class")
    val errorClass: String? = null,
    @SerializedName("failed_step")
    val failedStep: Int = 0,
    @SerializedName("http_status")
    val httpStatus: Int = 0,
    @SerializedName("elapsed_ms")
    val elapsedMs: Long = 0L,
    @SerializedName("attempted_at")
    val attemptedAt: Long = 0L,
    @SerializedName("minted_ok")
    val mintedOk: Boolean = false,
)
