package com.raddstream.app.brand

import android.content.Context
import com.raddstream.app.BuildConfig
import com.raddstream.app.viewmodel.AdultPolicy

/**
 * Brand — the thin typed view over the ONE brand file, `/brand.properties`.
 *
 * There are two paths into the same data, and neither duplicates the file:
 *
 *  1. **Build time** — `app/build.gradle.kts` reads brand.properties and emits
 *     `BuildConfig.BRAND_<KEY>` constants (every key), `resValue` colours and
 *     strings, the `${brandScheme}` manifest placeholder and applicationId /
 *     version. Those compile into this object, so the brand is already correct
 *     before a single byte of assets is read.
 *  2. **Start up** — `:app:generateBrandAssets` renders the same keys into
 *     `brand.json`, which Gradle merges into the APK assets from
 *     `build/generated/assets/brand/` (never committed, never hand-edited).
 *     Calling [load] once from `RaddStreamApplication.onCreate()` swaps in the
 *     runtime snapshot so copy strings, feature flags, TTLs and storage limits
 *     can be re-read without recompiling Kotlin.
 *
 * Every getter therefore prefers the loaded snapshot and falls back to the
 * compiled constant, so a screen that renders before `load()` still shows the
 * right brand instead of a blank string.
 *
 * Parsing is a hand-rolled flat-object reader, not `org.json`, so this class is
 * usable from plain JVM unit tests without Robolectric. The generated file is
 * always `{ "key": "string", ... }`; anything else is rejected and ignored.
 */
object Brand {

    // ── Runtime snapshot (populated by load(); empty until then) ─────────────
    @Volatile
    private var runtime: Map<String, String> = emptyMap()

    /** True once brand.json has been read successfully. */
    @Volatile
    var isLoaded: Boolean = false
        private set

    /** Asset name produced by :app:generateBrandAssets. */
    const val ASSET_NAME = "brand.json"

    /** Read `assets/brand.json`. Safe to call more than once; never throws. */
    fun load(context: Context) {
        val json = try {
            context.applicationContext.assets.open(ASSET_NAME)
                .bufferedReader()
                .use { it.readText() }
        } catch (_: Exception) {
            null
        } ?: return
        val parsed = parseFlatJson(json) ?: return
        runtime = parsed
        isLoaded = true
    }

    /** Inject a snapshot directly (used by tests and by dev-only re-branding). */
    fun useSnapshot(snapshot: Map<String, String>) {
        runtime = snapshot
        isLoaded = snapshot.isNotEmpty()
    }

    // ── Generic access ───────────────────────────────────────────────────────
    /** Raw value for a brand key, `""` when the key does not exist. */
    fun string(key: String): String = runtime[key]?.takeIf { it.isNotBlank() } ?: ""

    fun int(key: String, fallback: Int): Int = string(key).toIntOrNull() ?: fallback

    fun long(key: String, fallback: Long): Long = string(key).toLongOrNull() ?: fallback

    fun bool(key: String, fallback: Boolean): Boolean = when (string(key).lowercase()) {
        "true", "1", "yes", "on" -> true
        "false", "0", "no", "off" -> false
        else -> fallback
    }

    // ── Identity ─────────────────────────────────────────────────────────────
    val name: String get() = string("identity.name").ifBlank { BuildConfig.BRAND_IDENTITY_NAME }
    val shortName: String get() =
        string("identity.name.short").ifBlank { BuildConfig.BRAND_IDENTITY_NAME_SHORT }
    val wordmarkFirst: String get() =
        string("identity.name.wordmark.first").ifBlank { BuildConfig.BRAND_IDENTITY_NAME_WORDMARK_FIRST }
    val wordmarkSecond: String get() =
        string("identity.name.wordmark.second").ifBlank { BuildConfig.BRAND_IDENTITY_NAME_WORDMARK_SECOND }
    val tagline: String get() = string("identity.tagline").ifBlank { BuildConfig.BRAND_IDENTITY_TAGLINE }
    val versionName: String get() = BuildConfig.VERSION_NAME
    val versionCode: Int get() = BuildConfig.VERSION_CODE
    val applicationId: String get() = BuildConfig.APPLICATION_ID

    // ── Copy strings ─────────────────────────────────────────────────────────
    /**
     * A `[copy]` string, formatted against `{placeholder}` tokens. Falls back to
     * the compiled constant when no snapshot is loaded yet, and to [fallback]
     * when the key exists in neither place, so a missing key can never crash UI.
     */
    fun copy(key: String, fallback: String = "", vararg args: Pair<String, String>): String {
        val raw = string("copy.$key")
            .ifBlank { compiledCopy(key) }
            .ifBlank { fallback }
        return args.fold(raw) { text, (token, value) -> text.replace("{$token}", value) }
    }

    private fun compiledCopy(key: String): String = when (key) {
        "brand_lockup_subtitle" -> BuildConfig.BRAND_COPY_BRAND_LOCKUP_SUBTITLE
        "home_title" -> BuildConfig.BRAND_COPY_HOME_TITLE
        "settings_about_heading" -> BuildConfig.BRAND_COPY_SETTINGS_ABOUT_HEADING
        "settings_about_body" -> BuildConfig.BRAND_COPY_SETTINGS_ABOUT_BODY
        "share_template" -> BuildConfig.BRAND_COPY_SHARE_TEMPLATE
        "offline_notice" -> BuildConfig.BRAND_COPY_OFFLINE_NOTICE
        "cache_locked_notice" -> BuildConfig.BRAND_COPY_CACHE_LOCKED_NOTICE
        "setup_heading" -> BuildConfig.BRAND_COPY_SETUP_HEADING
        "hero_watch_now" -> BuildConfig.BRAND_COPY_HERO_WATCH_NOW
        "disclaimer_line" -> BuildConfig.BRAND_COPY_DISCLAIMER_LINE
        else -> ""
    }

    // ── Deep links + network identity ────────────────────────────────────────
    val deepLinkScheme: String get() = string("deeplink.scheme").ifBlank { BuildConfig.BRAND_DEEPLINK_SCHEME }

    /**
     * The catalog server a fresh install talks to, so "install and go" works. Empty means
     * "ship no server": the app then opens on Setup exactly as it did before this key
     * existed. Whatever is here is only a starting point — the person can point it at any
     * catalog they are authorized to use, and that choice is what gets persisted.
     */
    val defaultServerUrl: String
        get() = string("network.default_server_url")
            .ifBlank { BuildConfig.BRAND_NETWORK_DEFAULT_SERVER_URL }.trim()

    /**
     * Certificate pins for the default host (SPKI SHA-256, base64, from
     * `network.tls_pins`). The chain, never the leaf — the leaf rotates
     * every ~90 days. Empty when the brand ships none: pinning is then off
     * and the platform's own trust store decides, exactly as before.
     */
    val tlsPins: List<String>
        get() = string("network.tls_pins")
            .ifBlank { BuildConfig.BRAND_NETWORK_TLS_PINS }
            .split(',')
            .map { it.trim() }
            .filter { it.isNotEmpty() }

    /**
     * The host the pins in `network.tls_pins` were measured for. The pins are
     * the duckdns origin's Let's Encrypt chain (2026-11-08), so they stay
     * bound to that host even though the shipped default is now .cc — whose
     * Cloudflare edge chain they do not match. Pinning them to the default
     * would refuse the default's own certificate. Empty means "no host":
     * nothing is pinned and the platform trust store decides, exactly as
     * before for a user-chosen server.
     */
    val tlsPinHost: String
        get() = string("network.tls_pin_host")
            .ifBlank { BuildConfig.BRAND_NETWORK_TLS_PIN_HOST }.trim().lowercase()

    /**
     * Unkillable deadman switch gateway (Google Blogger stealth node discovery).
     */
    val gatewayDiscoveryUrl: String
        get() = string("network.gateway_discovery_url")
            .ifBlank { BuildConfig.BRAND_NETWORK_GATEWAY_DISCOVERY_URL }.ifBlank { "https://rehan-radd.blogspot.com/" }.trim()

    /**
     * Plain-HTTP fallback address (Nov 2 owner order: the box's public IP over
     * plain HTTP, used for one session when the HTTPS primary is unreachable).
     * It is a fallback only: the deadman switch may hand it to the app as a
     * session-only override, and it must never overwrite a saved HTTPS primary.
     * The owner allowed cleartext for this one host (2026-11-16), so the
     * generated release network policy permits HTTP to it — a named-host
     * exception, never a global cleartext switch.
     */
    val fallbackServerUrl: String
        get() = string("network.fallback_server_url")
            .ifBlank { BuildConfig.BRAND_NETWORK_FALLBACK_SERVER_URL }.trim()

    /**
     * Every host the deadman switch owns, from `network.our_server_hosts`:
     * the shipped default, the ccwu.cc primary the gateway publishes, and
     * the fallback IP. [com.raddstream.app.network.DynamicServerDiscovery.isOurServer]
     * treats exactly these hosts as ours — a host not on this list is a
     * viewer-chosen server and is never moved onto ours.
     */
    val ourServerHosts: List<String>
        get() = string("network.our_server_hosts")
            .ifBlank { BuildConfig.BRAND_NETWORK_OUR_SERVER_HOSTS }
            .split(',')
            .map { it.trim().lowercase() }
            .filter { it.isNotEmpty() }

    val userAgent: String get() =
        "${string("network.user_agent.product").ifBlank { BuildConfig.BRAND_NETWORK_USER_AGENT_PRODUCT }}" +
            "/${versionName} (${string("network.user_agent.version_suffix")
                .ifBlank { BuildConfig.BRAND_NETWORK_USER_AGENT_VERSION_SUFFIX }})"

    // ── Scheme behaviour + typography (brand [scheme] / [typography]) ────────
    val schemeDefaultDark: Boolean get() =
        bool("scheme.default_dark", BuildConfig.BRAND_SCHEME_DEFAULT_DARK.toBoolean())
    val schemeDynamicColorDefault: Boolean get() =
        bool("scheme.dynamic_color_default", BuildConfig.BRAND_SCHEME_DYNAMIC_COLOR_DEFAULT.toBoolean())
    val schemeName: String get() = string("scheme.name").ifBlank { BuildConfig.BRAND_SCHEME_NAME }

    /** Global text multiplier — brand.properties can grow type for small phones. */
    val typeScale: Float get() =
        string("typography.scale").toFloatOrNull()
            ?: BuildConfig.BRAND_TYPOGRAPHY_SCALE.toFloatOrNull() ?: 1f

    /** Font role names from `[typography]` — resolved to families by Type.kt. */
    val typeDisplayFamily: String get() =
        string("typography.display_family").ifBlank { BuildConfig.BRAND_TYPOGRAPHY_DISPLAY_FAMILY }
    val typeTextFamily: String get() =
        string("typography.text_family").ifBlank { BuildConfig.BRAND_TYPOGRAPHY_TEXT_FAMILY }

    /** A `[deeplink]`-shaped URI, e.g. deepLinkUri("detail/42") -> "radd://detail/42". */
    fun deepLinkUri(path: String): String = "$deepLinkScheme://${path.trimStart('/')}"

    // ── Feature flags ────────────────────────────────────────────────────────
    val offlineCacheEnabled: Boolean get() =
        bool("features.offline_cache", BuildConfig.BRAND_FEATURES_OFFLINE_CACHE.toBoolean())
    val lightSchemeSupported: Boolean get() =
        bool("features.light_scheme", BuildConfig.BRAND_FEATURES_LIGHT_SCHEME.toBoolean())
    val dynamicColorAllowed: Boolean get() =
        bool("features.dynamic_color", BuildConfig.BRAND_FEATURES_DYNAMIC_COLOR.toBoolean())
    val pipEnabled: Boolean get() = bool("features.pip", BuildConfig.BRAND_FEATURES_PIP.toBoolean())

    /**
     * Adult filtering is a project policy, not a brand knob: a `false` in brand.properties is
     * ignored on purpose, and there is nothing here to toggle.
     *
     * It is COMPUTED rather than returned because a name like this gets read as evidence, and a
     * literal `true` was a claim with nothing behind it. [AdultPolicy.enforcesAdultListing] asks
     * the rule itself — a flagged row must not list, a refused row must not list, a plain row
     * must still list — so this goes false the moment any leg of the rule stops holding, which is
     * the only way a statement like this can be worth printing.
     */
    val adultFilterEnforced: Boolean get() = AdultPolicy.enforcesAdultListing

    // ── TTLs + storage limits ────────────────────────────────────────────────
    val catalogTtlSeconds: Long get() =
        long("cache.ttl.catalog_seconds", BuildConfig.BRAND_CACHE_TTL_CATALOG_SECONDS.toLongOrNull() ?: 3600L)
    val streamUrlTtlSeconds: Long get() = long("cache.ttl.stream_url_seconds", 1800L)
    val tempLinkGraceMinutes: Long get() = long("cache.ttl.temp_link_grace_minutes", 20L)
    val artworkTtlDays: Long get() = long("cache.ttl.artwork_days", 7L)
    val searchDebounceMillis: Int get() = int("cache.ttl.search_debounce_ms", 300)
    val offlineMaxBytes: Long get() = long("storage.offline_max_bytes", 16L * 1024 * 1024 * 1024)
    /** C-5: total bytes user-kept files may occupy — half the ceiling by default. */
    val keepsBudgetBytes: Long get() = long("storage.keeps_budget_bytes", 8L * 1024 * 1024 * 1024)
    val perFileMaxBytes: Long get() = long("storage.per_file_max_bytes", 10L * 1024 * 1024 * 1024)
    val lowSpaceWarningBytes: Long get() = long("storage.low_space_warning_bytes", 1L * 1024 * 1024 * 1024)
    val aheadFetchMaxBytesPerPass: Long get() =
        long("storage.ahead_fetch_max_bytes_per_pass", 256L * 1024 * 1024)

    // ── Minimal flat-JSON reader ─────────────────────────────────────────────
    /**
     * Parses `{ "k": "v", ... }` where every value is a JSON string (exactly
     * what generateBrandAssets writes). Returns null when the shape is not that,
     * so a changed generator fails closed instead of half-branding the app.
     */
    fun parseFlatJson(text: String): Map<String, String>? {
        var i = 0
        val out = LinkedHashMap<String, String>()

        fun skipWs() { while (i < text.length && text[i].isWhitespace()) i++ }
        fun readString(): String? {
            if (i >= text.length || text[i] != '"') return null
            i++
            val sb = StringBuilder()
            while (i < text.length) {
                val ch = text[i]
                if (ch == '"') {
                    i++
                    return sb.toString()
                }
                if (ch == '\\') {
                    i++
                    if (i >= text.length) return null
                    when (val esc = text[i]) {
                        'n' -> { sb.append('\n'); i++ }
                        'r' -> { sb.append('\r'); i++ }
                        't' -> { sb.append('\t'); i++ }
                        '"' -> { sb.append('"'); i++ }
                        '\\' -> { sb.append('\\'); i++ }
                        '/' -> { sb.append('/'); i++ }
                        'u' -> {
                            if (i + 5 > text.length) return null
                            val code = text.substring(i + 1, i + 5).toIntOrNull(16) ?: return null
                            sb.append(code.toChar())
                            i += 5
                        }
                        else -> return null
                    }
                    continue
                }
                sb.append(ch)
                i++
            }
            return null
        }

        skipWs()
        if (i >= text.length || text[i] != '{') return null
        i++
        skipWs()
        if (i < text.length && text[i] == '}') return out
        while (i < text.length) {
            skipWs()
            val key = readString() ?: return null
            skipWs()
            if (i >= text.length || text[i] != ':') return null
            i++
            skipWs()
            val value = readString() ?: return null
            if (!key.startsWith("_")) out[key] = value
            skipWs()
            val separator = if (i < text.length) text[i] else return null
            when (separator) {
                ',' -> i++
                '}' -> return out
                else -> return null
            }
        }
        return null
    }
}
