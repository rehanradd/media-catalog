package com.raddstream.app.network

import com.google.gson.Gson
import com.raddstream.app.BuildConfig
import com.raddstream.app.brand.Brand
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.Telemetry
import com.raddstream.app.diagnostics.DiagnosticsBus
import java.io.IOException
import java.net.URI
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.util.Locale
import java.util.concurrent.TimeUnit
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.first
import okhttp3.Cache
import okhttp3.CertificatePinner
import okhttp3.HttpUrl
import okhttp3.Interceptor
import okhttp3.OkHttpClient
import okhttp3.Response
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * The v1 detail path — GET /api/v1/posts/{numeric-id} — whose 55-89 KB
 * body gets the longer read budget in [ApiProvider]'s timeout
 * interceptor (screenshot-fix 2026-11-16). The regex form keeps the
 * list/search prefix location (/api/v1/posts) on the default budget.
 */
internal val DETAIL_PATH_REGEX: Regex = Regex("^/api/v1/posts/[0-9]+$")

/** The shared client's read timeout — the budget every call gets unless [readTimeoutSecondsForPath] says longer. Int, not Long: this project's OkHttp `Chain.withReadTimeout` / `withConnectTimeout` take Int seconds, and a Long budget failed `compileDebugKotlin` (CI 43930521368). */
internal const val DEFAULT_READ_TIMEOUT_SECONDS: Int = 15

/**
 * The read timeout, in seconds, for one catalog path (screenshot-fix
 * 2026-11-16). The big bodies get longer budgets — the v2 works detail
 * is a 441 KB payload (60 s), the Live TV channel list is 167 KB
 * (45 s), a v1 detail is 55-89 KB (30 s) — because at the 2-25 KB/s
 * the owner's phone showed, the 15 s default killed every attempt
 * mid-body. Everything else keeps the 15 s default. Pure, so
 * [ApiProviderTimeoutTest] pins the mapping without a network call.
 */
internal fun readTimeoutSecondsForPath(path: String): Int = when {
    path.startsWith("/api/v2/works/") -> 60
    path == "/api/v1/live-tv/channels" -> 45
    DETAIL_PATH_REGEX.matches(path) -> 30
    else -> DEFAULT_READ_TIMEOUT_SECONDS
}

/**
 * Diagnostics overhaul (2026-11-29): how much of a response body the
 * timing interceptor may peek to decide "no data" — 2 KB of the head,
 * never the whole body, never a consume. A 441 KB detail body costs
 * this exactly the first 2 KB; a genuinely empty body reads as "".
 */
internal const val EMPTY_API_BODY_PEEK_BYTES: Long = 2_048L

/**
 * True when this API response carried no data: no body at all, a
 * zero-length body, or a body that is only an empty JSON value
 * (`[]`, `{}`, `null`, blank). The peek copies at most
 * [EMPTY_API_BODY_PEEK_BYTES] and never consumes the body, so the
 * converter still reads the full answer afterwards. A 200 with
 * `{"ok":true,"items":[]}` is NOT empty here — that is a valid
 * answered page the repository reads as "nothing on this page", and
 * only the repository knows the items list is empty; the transport
 * layer must not claim it. Never throws: an unreadable body reads as
 * "not empty" rather than failing the call it was measuring.
 */
internal fun isEmptyApiBody(response: Response): Boolean {
    val body = response.body ?: return true
    if (body.contentLength() == 0L) return true
    return runCatching {
        val peeked = response.peekBody(EMPTY_API_BODY_PEEK_BYTES).body?.string().orEmpty().trim()
        peeked.isEmpty() || peeked == "[]" || peeked == "{}" || peeked == "null"
    }.getOrDefault(false)
}

/**
 * The account surface: every route whose request carries the sync key, or
 * whose response mints one. POST /api/v2/account and /anonymous take no key
 * but answer one — so the path rule, not just the header rule, has to cover
 * them. (H-4, 2026-11-24.)
 */
internal fun isAccountRoute(path: String): Boolean {
    val clean = path.trim().trimEnd('/')
    return clean == "/api/v2/account" || clean.startsWith("/api/v2/account/")
}

/**
 * True when this address is the plain-HTTP fallback itself: the deadman-switch
 * address from Brand (http://92.4.95.252), reached over plain HTTP. A
 * viewer-pointed server on the same address counts too — it is the fallback
 * whether the deadman switch handed it over or the viewer typed it in.
 * Anything else — an HTTPS catalog, a LAN server, a loopback test server —
 * is not the fallback, and this function says so. Pure, so the guard tests
 * pin it without a network call.
 */
internal fun isFallbackCleartextUrl(url: String): Boolean {
    val uri = runCatching { URI(url.trim()) }.getOrNull() ?: return false
    if (uri.scheme?.lowercase(Locale.ROOT) != "http") return false
    val fallbackHost = runCatching { URI(Brand.fallbackServerUrl).host }.getOrNull()
        ?: return false
    return uri.host?.equals(fallbackHost, ignoreCase = true) == true
}

/**
 * True when this request must never leave the phone over its own transport:
 * the client is running on a cleartext fallback session and the request
 * carries a credential — the sync key in `Authorization`, the VIP pass in
 * [VIP_PASS_HEADER] — or it targets the account surface, whose responses
 * carry a freshly minted key. A signed-out catalog read on the same session
 * is not blocked: the catalog is not private, and the deadman-switch
 * fallback exists for exactly those reads. Pure, so
 * ApiProviderCleartextAuthTest pins it without a network call.
 */
internal fun isAuthTrafficBlocked(
    url: HttpUrl,
    hasAuthorization: Boolean,
    hasVipPass: Boolean,
    isFallbackSession: Boolean,
): Boolean {
    if (!url.scheme.equals("http", ignoreCase = true)) return false
    if (!isFallbackSession && !isFallbackCleartextUrl(url.toString())) return false
    if (hasAuthorization || hasVipPass) return true
    return isAccountRoute(url.encodedPath)
}

/**
 * The fail-closed guard for authenticated traffic (H-4, 2026-11-24): the
 * sync key used to cross in cleartext whenever the deadman switch had handed
 * the app the plain-HTTP fallback, because the fallback steers the whole
 * Retrofit client. A factory, not a single instance: the flag is baked in at
 * client-build time in [ApiProvider.forServer], from the session decision —
 * a client built for a fallback session refuses, any other client passes
 * everything through. Installed first, so a refused request never reaches
 * the cache, the timeout or the header interceptors — and never leaves the
 * phone. A refusal throws [IOException], the same failure the callers
 * already treat as "couldn't reach the catalog", so sign-in, sync, coins
 * and VIP simply read as unavailable until the catalog is reached over
 * HTTPS again.
 */
internal fun cleartextAuthGuardInterceptor(isFallbackSession: Boolean): Interceptor =
    Interceptor { chain ->
        val request = chain.request()
        if (isAuthTrafficBlocked(
                request.url,
                request.header("Authorization") != null,
                request.header(VIP_PASS_HEADER) != null,
                isFallbackSession,
            )
        ) {
            throw IOException(
                "Account and authenticated traffic never travels over the plain-HTTP " +
                    "fallback: sign-in, sync, coins and VIP are unavailable until " +
                    "the catalog is reached over HTTPS again.",
            )
        }
        chain.proceed(request)
    }

/**
 * Builds (and caches) the Retrofit client for the server the user picked.
 *
 * WHAT IS DELIBERATELY NOT INSTALLED: no `HttpLoggingInterceptor`. Even with provenance gone
 * from every response, a media URL is a bearer token for a live stream and the redirect chain
 * leaves it in OkHttp's BODY-level logs, and therefore into bug reports and `adb bugreport`
 * (App/AGENTS.md §3). If a future build adds a logger, it must be a redacting one, not the
 * stock interceptor.
 *
 * There is also no `If-None-Match` / ETag handling: the v1 server sends no ETag, and the v2
 * contract's ETag/304 support is not served yet — see `models/EndpointGaps.kt`.
 *
 * Feel-instant S1 (Nov 2026): the client DOES carry a 50 MB disk cache
 * ([httpCache], provided by [HttpCacheModule]) with two interceptors — a
 * network interceptor that forces `Cache-Control: public, max-age=…` onto
 * cacheable GET responses the server left unannotated, and an application
 * interceptor that serves those GETs stale while offline. Both are
 * allowlisted to the catalog read paths; POST `/api/v2/play`, auth and panel
 * calls never touch the cache. The two constructor parameters default to
 * null so plain-JVM tests keep constructing `ApiProvider(settings)` — a
 * null cache means no disk cache, exactly as before.
 *
 * H-4 (2026-11-24): the client DOES carry one guard interceptor —
 * [cleartextAuthGuardInterceptor], installed first — that refuses account and
 * authenticated traffic on a cleartext fallback session. The deadman-switch
 * fallback is catalog reads only; the sync key never crosses it in the clear
 * again. A viewer-pointed HTTP server is not a fallback session and keeps
 * working, with the transport disclosed on the account screen.
 *
 * Open, with [current] open, so a test can stand in a provider that throws
 * without a server (Session 157): the detail path must answer null on a
 * provider failure, and that contract is only pinnable through a fake.
 */
@Singleton
open class ApiProvider @Inject constructor(
    private val settingsRepository: ServerSettingsRepository,
    private val httpCache: Cache? = null,
    private val cacheFreshnessInterceptor: CacheFreshnessInterceptor? = null,
) {
    @Volatile
    private var cachedBaseUrl: String? = null

    @Volatile
    private var cachedApi: RaddStreamApi? = null

    /**
     * The address THIS PROCESS is using instead of the saved one, and the saved
     * value the choice was made from.
     *
     * Session-only by design: a fallback to a plain-HTTP address is a decision
     * about the network right now, not a preference. It lives only in memory,
     * so a process death ends it and the next launch tries the saved address
     * first again — and it is never written to settings.
     *
     * Keying it to the saved value is what keeps that cache honest. A viewer
     * who changes server mid-session must land on the new one immediately, not
     * stay frozen on a fallback decided from the old one: [resolveSessionUrl]
     * drops the override the moment the saved value moves.
     */
    @Volatile
    private var sessionDecision: SessionDecision? = null

    private data class SessionDecision(val savedUrl: String, val sessionUrl: String)

    /**
     * Use [sessionUrl] for the rest of this process instead of [savedUrl], without
     * persisting anything. Only the deadman switch calls this, with a candidate
     * it already probed; both URLs are normalized here so the key comparison in
     * [resolveSessionUrl] is exact.
     */
    fun useSessionServerUrl(savedUrl: String, sessionUrl: String) {
        sessionDecision = SessionDecision(
            savedUrl = normalizeServerUrl(savedUrl),
            sessionUrl = normalizeServerUrl(sessionUrl),
        )
    }

    /** Drop the session override, if any — the saved address is live again. */
    fun clearSessionServerUrl() {
        sessionDecision = null
        // The cached client was built for the overridden address; drop it so
        // the next read answers from the saved address instead of a cleared
        // fallback.
        cachedBaseUrl = null
        cachedApi = null
    }

    /**
     * The address this process actually talks to for [savedUrl]: the session
     * override when one was decided from exactly this saved value, the saved
     * value itself otherwise. A saved value that moved since the decision
     * clears the override, so a mid-session server change is never shadowed
     * by a stale fallback.
     */
    fun resolveSessionUrl(savedUrl: String): String {
        // Normalize eagerly: a malformed saved URL must still throw here, the
        // way currentBaseUrl() always did (ApiProviderBaseUrlTest pins it) —
        // swallowing it would turn a broken setting into a silent wrong one.
        val saved = normalizeServerUrl(savedUrl)
        val decision = sessionDecision ?: return saved
        if (decision.savedUrl != saved) {
            sessionDecision = null
            return saved
        }
        return decision.sessionUrl
    }

    fun forServer(serverUrl: String): RaddStreamApi {
        val baseUrl = normalizeServerUrl(serverUrl)
        cachedApi?.let { api ->
            if (cachedBaseUrl == baseUrl) return api
        }

        synchronized(this) {
            cachedApi?.let { api ->
                if (cachedBaseUrl == baseUrl) return api
            }

            // The pins belong to the host they were measured for
            // (`network.tls_pin_host` — the duckdns origin's Let's Encrypt
            // chain), not to the default as such. The .cc default is served
            // through Cloudflare on a different chain, so pinning the Let's
            // Encrypt set to it would refuse its certificate.
            val pinHost = Brand.tlsPinHost.takeIf { it.isNotBlank() }
            // H-4 (2026-11-24): the guard applies only on a cleartext fallback
            // session — the deadman switch handed this process a plain-HTTP
            // override, so the client it builds must never carry a credential.
            // A viewer-pointed HTTP server (a LAN catalog, a loopback test
            // server) is not a fallback session and keeps working; the
            // fallback address itself is also caught by
            // isFallbackCleartextUrl inside the rule, so a viewer who typed
            // the fallback address in by hand is refused the same way.
            val isFallbackSession = sessionDecision?.sessionUrl == baseUrl &&
                URI(baseUrl).scheme?.lowercase(Locale.ROOT) == "http"
            val clientBuilder = OkHttpClient.Builder()
                .connectTimeout(10, TimeUnit.SECONDS)
                .readTimeout(15, TimeUnit.SECONDS)
                // Feel-instant S1: the 50 MB disk cache for catalog GETs, plus
                // the cache-freshness interceptor (added first, so a stale serve
                // short-circuits before the timeout/UA interceptors touch the
                // request) and the network interceptor that forces a max-age
                // onto unannotated catalog responses. A null cache (tests, or
                // a build without the module) means no disk cache, as before.
                .cache(httpCache)
                .addNetworkInterceptor(CacheControlNetworkInterceptor())
                // H-4 (2026-11-24): the cleartext guard goes first, before the
                // cache-freshness interceptor — a refused request must never be
                // served stale from the cache either, and never leave the phone.
                .addInterceptor(cleartextAuthGuardInterceptor(isFallbackSession))
                .apply { cacheFreshnessInterceptor?.let { addInterceptor(it) } }
                // Screenshot-fix (2026-11-16): the 15 s read timeout is a
                // per-read silence budget, and the big catalog bodies do
                // not fit it on a slow connection — GET /api/v2/works/{id}
                // is a 441 KB payload (measured 2026-11-16) and the Live TV
                // channel list is 167 KB, so at the 2-25 KB/s the owner's
                // phone showed, every attempt died mid-body and the detail
                // retry burned all 4 attempts before showing
                // "Couldn't load this title" — a load that was merely slow
                // read as a failure. The big bodies get a longer read
                // budget (see [readTimeoutSecondsForPath]); the default
                // stays 15 s for everything else, so a dead small call
                // still fails fast. Per-request, not a second client: the
                // timeout rides the call, and the retry policy in
                // DetailViewModel still bounds the attempts.
                .addInterceptor { chain ->
                    val path = chain.request().url.encodedPath
                    val readSeconds = readTimeoutSecondsForPath(path)
                    val timeoutChain = if (readSeconds != DEFAULT_READ_TIMEOUT_SECONDS) {
                        chain.withReadTimeout(readSeconds, TimeUnit.SECONDS)
                            .withConnectTimeout(15, TimeUnit.SECONDS)
                    } else {
                        chain
                    }
                    timeoutChain.proceed(timeoutChain.request())
                }
                // Every request carries the app's own User-Agent, including its
                // version name: the config fetch is how the server learns
                // which build is asking, and the discovery probes already
                // send this same string. No header, no version on the wire.
                //
                // Tracking A adds the install headers on top, and only once
                // the viewer said yes to anonymous totals: `X-Install-Id` (a
                // random id minted on accept, never derived from the phone),
                // `X-App-Version`, `X-Device-Class` (low/mid/high from RAM),
                // `X-Region` (the viewer's region card), the two language
                // choices, and `Accept-Language` (the server reads only its
                // region subtag). A viewer who declined or was never asked
                // sends exactly what this client sent before — the User-Agent
                // alone — and the server falls back to the credential digest,
                // as it always did.
                .addInterceptor { chain ->
                    val builder = chain.request().newBuilder()
                        .header("User-Agent", Brand.userAgent)
                    if (Telemetry.consentAccepted) {
                        Telemetry.installId?.let { builder.header("X-Install-Id", it) }
                        builder.header("X-App-Version", Telemetry.appVersion)
                        builder.header("X-Device-Class", Telemetry.deviceClass)
                        Telemetry.region?.let { builder.header("X-Region", it) }
                        Telemetry.audioLanguage?.takeIf { it.isNotBlank() }
                            ?.let { builder.header("X-Audio-Lang", it) }
                        Telemetry.subtitleLanguage?.takeIf { it.isNotBlank() }
                            ?.let { builder.header("X-Subtitle-Lang", it) }
                        builder.header("Accept-Language", Telemetry.acceptLanguage)
                    }
                    chain.proceed(builder.build())
                }
            // Certificate pinning, pin host only: `certificatePinnerFor`
            // returns null for any other server (or no pins), so a user-chosen
            // catalog is never pinned and the platform trust store decides.
            certificatePinnerFor(baseUrl, pinHost, Brand.tlsPins)?.let {
                clientBuilder.certificatePinner(it)
            }
            // APP-13: the diagnostics timing interceptor (review B-2 + U-1).
            // Added ONLY in debug builds — the release client has no
            // diagnostics interceptor at all. It records structured fields
            // only — method, redacted path, status, duration — never headers
            // or bodies (a media URL is a bearer credential; App/AGENTS.md
            // §3). The duration is measured with `System.nanoTime()` around
            // `chain.proceed` BEFORE any recording happens (review R-2), so
            // logging cannot push a borderline call over the slow threshold;
            // the `Date` header rides along for the R-4 clock offset. A
            // cancelled call records nothing: a debounce cancel is not an
            // error, and the Problems tab must not fill with them. The
            // recording itself lives in the debug implementation via
            // `DiagnosticsBus` — a no-op in release.
            //
            // Diagnostics overhaul (2026-11-29, Revyl retest build 2329):
            // every call now also records its outcome ([ApiOutcome]) and
            // its short human cause ([apiFailureCause]), computed here
            // from the live failure — a timeout reads as a timeout, not
            // as a bare "no response". A 2xx with an empty body is
            // NO_DATA, never an error. The empty-body peek reads at most
            // 2 KB of the response head ([isEmptyApiBody]) and never
            // consumes the body; the per-endpoint counters update in the
            // recorder under its own lock, with no disk I/O on this
            // thread. Still debug-only by design: in release
            // `DiagnosticsBus` is the no-op, so there is nothing to
            // record into — the Problems screen itself is debug-only.
            if (BuildConfig.DEBUG) {
                clientBuilder.addInterceptor { chain ->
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
            val client = clientBuilder.build()
            // MUST be buildRaddGson(), not GsonBuilder().create(): the v1 wire sends
            // `is_temporary` as 1/0 on /api/v1/posts/{id} and as true/false on
            // /api/v1/stream, and keeps INTEGER-affinity columns as TEXT when the scraped
            // value did not look numeric. The stock config throws on both. See RaddGson.kt.
            val gson: Gson = buildRaddGson()
            val api = Retrofit.Builder()
                .baseUrl(baseUrl)
                .client(client)
                .addConverterFactory(GsonConverterFactory.create(gson))
                .build()
                .create(RaddStreamApi::class.java)

            cachedBaseUrl = baseUrl
            cachedApi = api
            return api
        }
    }

    open suspend fun current(): RaddStreamApi {
        val savedUrl = settingsRepository.serverUrl.first()
            ?: throw IllegalStateException("Connect to a catalog server first.")
        return forServer(resolveSessionUrl(savedUrl))
    }

    /**
     * The normalized origin of the server the user connected to. Two jobs: build our own
     * redirector address with [streamRedirectUrl], and be the reference origin every hand-off
     * is checked against with [isSameOriginAsServer].
     *
     * Batch B detail regression (2026-11-14): this used to re-read DataStore and
     * re-normalize on every call, so a failure of that read AFTER a successful detail
     * response killed the whole load — the base-URL read sits after the network call in
     * `CatalogRepository.getWorkDetailV2`, and its narrow catch let the throw escape to
     * the detail error screen ("Failed to load details. Check connection.") even though
     * the API had answered 200. The Retrofit client is already built from this same URL
     * and cached, so a populated cache is the answer: return it without touching
     * storage. Only a cold start (no call yet) reads DataStore.
     *
     * Open for tests: a fake provider answers `current()` with a stub API and
     * `currentBaseUrl()` with a failing read, to pin the repository's fallback.
     */
    open suspend fun currentBaseUrl(): String {
        cachedBaseUrl?.let { cached ->
            // A session fallback decided from this exact saved value still
            // applies; any other cached value is the live answer already.
            val decision = sessionDecision
            if (decision != null && cached == decision.savedUrl) return decision.sessionUrl
            return cached
        }
        val savedUrl = settingsRepository.serverUrl.first()
            ?: throw IllegalStateException("Connect to a catalog server first.")
        return resolveSessionUrl(savedUrl)
    }
}

/**
 * The VIP pass as a request header (Session 126): `X-Radd-Vip-Pass: <pass>`.
 * The same verification as `?vip=` on the server side (`redact.VIP_PASS_HEADER`),
 * but the pass never enters a URL — so it never lands in WebView history, a
 * back-stack argument, or a bug report. Only the Embed WebView uses this form:
 * it loads our own redirector directly, so the header rides the one request
 * that needs it. The player and the download engine keep [withVipPass], because
 * they follow the 302 outside this process and a header cannot ride along.
 */
const val VIP_PASS_HEADER: String = "X-Radd-Vip-Pass"

/**
 * Our own redirector address for an opaque stream handle: `<server>/api/v1/stream?id=<handle>`.
 * This is the ONLY playable address this app ever builds, hands to an external player, or writes
 * into a download task. The server answers it with a 302, so no upstream host ever appears here.
 */
fun streamRedirectUrl(baseUrl: String, streamId: String): String {
    val origin = baseUrl.trim().run { if (endsWith("/")) dropLast(1) else this }
    val handle = URLEncoder.encode(streamId.trim(), StandardCharsets.UTF_8.name())
    return "$origin/api/v1/stream?id=$handle"
}

/**
 * Our own download address for an opaque stream handle: `<server>/api/v1/download?id=<handle>`.
 * The in-app device-download path fetches through this, never through the
 * play redirector and never through a browser: the server answers it with
 * a 302 to the file, exactly like `/api/v1/stream`, and the download
 * client follows it with Range resume. (The HLS keep engine still fetches
 * its playlist through the play redirector — a segmented keep, not a file
 * download.)
 */
fun downloadRedirectUrl(baseUrl: String, streamId: String): String {
    val origin = baseUrl.trim().run { if (endsWith("/")) dropLast(1) else this }
    val handle = URLEncoder.encode(streamId.trim(), StandardCharsets.UTF_8.name())
    return "$origin/api/v1/download?id=$handle"
}

/**
 * Appends a signed VIP pass to one of our own redirector/download URLs
 * (Session 123): `…?vip=<pass>`. A null or blank pass leaves the URL
 * untouched, so guests and free accounts send exactly what they sent
 * before. The pass — not the sync key — is what travels here, because the
 * player and the download engine follow the 302 outside this process and a
 * header cannot ride along, while a pass carries no user id and cannot be
 * pointed at a person. Callers fetch it once per URL build from
 * `SyncAccountRepository.currentVipPass()`; the value is cached there, so
 * this never costs a network call at play time.
 *
 * H-4 (2026-11-24): the fallback's plain-HTTP URL is also left untouched.
 * The pass is a bearer credential and a URL query is logged everywhere —
 * server logs, WebView history, bug reports — so it never rides the fallback
 * in cleartext: there the pass is dropped and the press answers 402 instead
 * of leaking it. Any other URL is untouched.
 */
fun withVipPass(url: String, pass: String?): String {
    if (pass.isNullOrBlank()) return url
    if (isFallbackCleartextUrl(url)) return url
    val encoded = URLEncoder.encode(pass.trim(), StandardCharsets.UTF_8.name())
    return url + if ("?" in url) "&vip=$encoded" else "?vip=$encoded"
}

/**
 * True only when [playUrl] is an absolute http(s) address on the SAME host+port as [baseUrl] —
 * the origin the user configured. Every hand-off in the app (external player, download, share)
 * checks this first, so an address belonging to anyone else is refused even if one somehow
 * reached a model.
 */
fun isSameOriginAsServer(playUrl: String?, baseUrl: String): Boolean {
    val target = playUrl?.trim()?.takeIf { it.isNotEmpty() } ?: return false
    val base = baseUrl.trim().takeIf { it.isNotEmpty() } ?: return false
    val targetUri = try { URI(target) } catch (_: Exception) { return false }
    val baseUri = try { URI(base) } catch (_: Exception) { return false }
    val scheme = targetUri.scheme?.lowercase(Locale.ROOT) ?: return false
    if (scheme != "http" && scheme != "https") return false
    val host = targetUri.host?.lowercase(Locale.ROOT) ?: return false
    val baseHost = baseUri.host?.lowercase(Locale.ROOT) ?: return false
    if (host != baseHost) return false
    val basePort = if (baseUri.port >= 0) baseUri.port else defaultPort(baseUri.scheme)
    val targetPort = if (targetUri.port >= 0) targetUri.port else defaultPort(targetUri.scheme)
    return basePort == targetPort
}

private fun defaultPort(scheme: String?): Int = when (scheme?.lowercase(Locale.ROOT)) {
    "https" -> 443
    "http" -> 80
    else -> -1
}

/**
 * Validate and normalize a user-entered server origin before passing it to Retrofit.
 * Credentials, query strings, and fragments are rejected rather than persisted.
 */
fun normalizeServerUrl(input: String): String {
    val value = input.trim()
    require(value.isNotEmpty()) { "Enter a server URL." }

    val uri = try {
        URI(value)
    } catch (_: Exception) {
        throw IllegalArgumentException("Enter a valid server URL.")
    }

    val scheme = uri.scheme?.lowercase(Locale.ROOT)
    require(scheme == "http" || scheme == "https") {
        "The server URL must start with http:// or https://."
    }
    require(!uri.host.isNullOrBlank()) { "The server URL must include a hostname." }
    require(uri.rawUserInfo == null && uri.rawQuery == null && uri.rawFragment == null) {
        "Do not include credentials, a query, or a fragment in the server URL."
    }

    val normalizedScheme = value.replaceFirst(
        Regex("^[A-Za-z][A-Za-z0-9+.-]*://"),
        "$scheme://",
    )
    return if (normalizedScheme.endsWith('/')) normalizedScheme else "$normalizedScheme/"
}

/**
 * The certificate pinner for one server, or null when pinning does not apply.
 *
 * Pins are enforced ONLY for the host they were measured for
 * (`network.tls_pin_host`, the duckdns origin's Let's Encrypt chain): a
 * user-chosen server is never pinned, and the shipped default is pinned
 * only when it IS that host — the .cc default is not, and an empty pin
 * list means the platform trust store decides, exactly as before.
 * `pinHost` comes from `Brand.tlsPinHost` — never a literal in this file,
 * so a re-skin moves the pins with the brand. A pin that fails to parse
 * throws here, at client build time: a bad pin must fail loudly, not
 * silently pin nothing.
 */
fun certificatePinnerFor(baseUrl: String, pinHost: String?, pins: List<String>): CertificatePinner? {
    if (pins.isEmpty()) return null
    val host = runCatching { URI(normalizeServerUrl(baseUrl)).host }.getOrNull() ?: return null
    if (pinHost.isNullOrBlank() || !host.equals(pinHost, ignoreCase = true)) return null
    return CertificatePinner.Builder().apply {
        pins.forEach { add(pinHost, "sha256/$it") }
    }.build()
}
