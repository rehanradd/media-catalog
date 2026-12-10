package com.raddstream.app.player.recipe

import com.raddstream.app.http.HttpHeaders
import com.raddstream.app.network.models.WireRecipe
import java.io.IOException
import java.net.SocketTimeoutException
import kotlinx.coroutines.delay
import okhttp3.FormBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import java.util.concurrent.TimeUnit

/**
 * Hybrid recipe engine (spec `hybrid-recipe-wire-spec-20261210.md` §1).
 *
 * Generic only: fetch a URL, follow redirects, extract a pattern, send
 * headers, wait. It knows no host names, no per-site logic, no secrets.
 * Step URLs and extracted values are never logged — a bridge URL can
 * carry a token, and the minted file URL is never written anywhere.
 *
 * The transport is injected so unit tests run the whole engine against a
 * fake that answers canned responses, with no network and no Android.
 */

/** One request the engine makes. */
data class RecipeHttpRequest(
    val url: String,
    val method: String = "GET",
    val headers: Map<String, String> = emptyMap(),
    /** Form fields for a POST (already ${var}-substituted by the engine). */
    val formFields: Map<String, String>? = null,
)

/** One response the engine saw. Bodies are capped (see [MAX_BODY_BYTES]). */
data class RecipeHttpResponse(
    val status: Int,
    val headers: Map<String, List<String>>,
    val body: String,
) {
    /** Case-insensitive single header value, or null. */
    fun header(name: String): String? {
        for ((key, values) in headers) {
            if (key.equals(name, ignoreCase = true)) return values.firstOrNull()
        }
        return null
    }
}

/** The one thing the engine needs from the network. */
interface RecipeTransport {
    suspend fun fetch(request: RecipeHttpRequest): RecipeHttpResponse
}

/**
 * The real transport: OkHttp with redirects OFF — the engine follows
 * them itself (up to [MAX_REDIRECTS]) only when the step asks, so a
 * `follow_redirects: false` step sees the 3xx response itself for
 * extraction instead of the redirect target.
 */
class OkHttpRecipeTransport(
    private val client: OkHttpClient = defaultClient(),
) : RecipeTransport {

    override suspend fun fetch(request: RecipeHttpRequest): RecipeHttpResponse {
        val builder = Request.Builder().url(request.url)
        for ((name, value) in HttpHeaders.sanitize(request.headers)) {
            builder.header(name, value)
        }
        val body = request.formFields?.let { fields ->
            FormBody.Builder().apply {
                for ((k, v) in fields) add(k, v)
            }.build()
        }
        when (request.method.uppercase()) {
            "HEAD" -> builder.head()
            "POST" -> builder.post(body ?: FormBody.Builder().build())
            else -> builder.get()
        }
        val response: Response = try {
            client.newCall(builder.build()).execute()
        } catch (e: SocketTimeoutException) {
            throw RecipeTimeoutException(e)
        } catch (e: IOException) {
            throw RecipeNetworkException(e)
        }
        return response.use { res ->
            val bytes = res.body?.bytes() ?: ByteArray(0)
            val capped = if (bytes.size > MAX_BODY_BYTES) bytes.copyOf(MAX_BODY_BYTES) else bytes
            RecipeHttpResponse(
                status = res.code,
                headers = res.headers.toMultimap(),
                body = capped.toString(Charsets.UTF_8),
            )
        }
    }

    companion object {
        /** A bridge page is HTML; a body past this is a file, not a page. */
        const val MAX_BODY_BYTES: Int = 2 * 1024 * 1024

        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .followRedirects(false)
            .followSslRedirects(false)
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .callTimeout(30, TimeUnit.SECONDS)
            .build()
    }
}

/** Thrown by a transport when the request times out. */
class RecipeTimeoutException(cause: Throwable) : IOException(cause)

/** Thrown by a transport on a DNS/TLS/connection failure. */
class RecipeNetworkException(cause: Throwable) : IOException(cause)

/** One step's captured output, for later `extract` steps to read. */
private data class StepOutput(
    val body: String,
    val headers: Map<String, List<String>>,
)

/**
 * Runs one recipe to a minted `file_url`.
 *
 * @param clock epoch millis, injected so tests pin the mint clock.
 */
class RecipeEngine(
    private val clock: () -> Long = System::currentTimeMillis,
) {

    /**
     * Execute [recipe] once. Returns [RecipeOutcome.Minted] with the fresh
     * file URL, or [RecipeOutcome.Failed] with the class/step/status for
     * the report. Never throws for a recipe failure — only a coroutine
     * cancellation escapes.
     */
    suspend fun mint(recipe: WireRecipe, transport: RecipeTransport): RecipeOutcome {
        recipe.validate()?.let { reason ->
            return RecipeOutcome.Failed(
                RecipeFailure(
                    errorClass = RecipeErrorClass.INVALID_RECIPE,
                    failedStep = 0,
                    detail = reason,
                ),
            )
        }
        val outputs = HashMap<String, StepOutput>()
        val headers = HttpHeaders.sanitize(recipe.headers)
        for ((index, step) in recipe.steps.withIndex()) {
            val stepNo = index + 1
            when (step.type?.trim()?.lowercase()) {
                "get", "post" -> {
                    val url = substitute(step.url.orEmpty(), outputs) ?: return RecipeOutcome.Failed(
                        RecipeFailure(
                            errorClass = RecipeErrorClass.EXTRACT_FAILED,
                            failedStep = stepNo,
                            detail = "unbound variable in url",
                        ),
                    )
                    val fields = step.fields?.mapValues { (_, v) ->
                        substitute(v, outputs)
                    }
                    if (fields?.values?.any { it == null } == true) {
                        return RecipeOutcome.Failed(
                            RecipeFailure(
                                errorClass = RecipeErrorClass.EXTRACT_FAILED,
                                failedStep = stepNo,
                                detail = "unbound variable in fields",
                            ),
                        )
                    }
                    val method = if (step.type.equals("post", ignoreCase = true)) {
                        "POST"
                    } else {
                        (step.method ?: "GET").uppercase()
                    }
                    val followRedirects = step.followRedirects ?: true
                    when (val captured = runStepHttp(
                        url = url,
                        method = method,
                        fields = fields?.mapValues { it.value!! },
                        headers = headers,
                        followRedirects = followRedirects,
                        expectStatus = step.expectStatus,
                        stepNo = stepNo,
                        transport = transport,
                    )) {
                        is StepResult.Failed -> return RecipeOutcome.Failed(captured.failure)
                        is StepResult.Captured -> outputs[step.out!!] =
                            StepOutput(captured.response.body, captured.response.headers)
                    }
                }
                "extract" -> {
                    val from = step.from!!
                    val source = resolveSource(from, outputs) ?: return RecipeOutcome.Failed(
                        RecipeFailure(
                            errorClass = RecipeErrorClass.EXTRACT_FAILED,
                            failedStep = stepNo,
                            detail = "unknown extract source",
                        ),
                    )
                    val regex = try {
                        Regex(step.pattern!!)
                    } catch (_: Exception) {
                        return RecipeOutcome.Failed(
                            RecipeFailure(
                                errorClass = RecipeErrorClass.INVALID_RECIPE,
                                failedStep = stepNo,
                                detail = "bad regex",
                            ),
                        )
                    }
                    val match = regex.find(source) ?: return RecipeOutcome.Failed(
                        RecipeFailure(
                            errorClass = RecipeErrorClass.EXTRACT_FAILED,
                            failedStep = stepNo,
                            detail = "pattern found nothing",
                        ),
                    )
                    val value = if (match.groupValues.size > 1) match.groupValues[1] else match.value
                    outputs[step.out!!] = StepOutput(value, emptyMap())
                }
                "delay" -> {
                    delay(step.ms ?: 0L)
                }
                else -> {
                    return RecipeOutcome.Failed(
                        RecipeFailure(
                            errorClass = RecipeErrorClass.INVALID_RECIPE,
                            failedStep = stepNo,
                            detail = "unknown step type",
                        ),
                    )
                }
            }
        }
        val fileUrl = outputs["file_url"]?.body?.trim()
        if (fileUrl.isNullOrBlank() || !isHttpUrl(fileUrl)) {
            return RecipeOutcome.Failed(
                RecipeFailure(
                    errorClass = RecipeErrorClass.EXTRACT_FAILED,
                    failedStep = recipe.steps.size,
                    detail = "no file_url bound",
                ),
            )
        }
        return RecipeOutcome.Minted(
            MintedRecipe(
                recipe = recipe,
                fileUrl = fileUrl,
                headers = headers,
                mintedAtMs = clock(),
            ),
        )
    }

    /**
     * One HTTP step, with manual redirect following. Returns the captured
     * response for the engine to stash, or the failure to report.
     */
    private suspend fun runStepHttp(
        url: String,
        method: String,
        fields: Map<String, String>?,
        headers: Map<String, String>,
        followRedirects: Boolean,
        expectStatus: List<Int>?,
        stepNo: Int,
        transport: RecipeTransport,
    ): StepResult {
        var currentUrl = url
        var hops = 0
        while (true) {
            val response = try {
                transport.fetch(
                    RecipeHttpRequest(
                        url = currentUrl,
                        method = method,
                        headers = headers,
                        formFields = fields,
                    ),
                )
            } catch (e: RecipeTimeoutException) {
                return StepResult.Failed(
                    RecipeFailure(
                        errorClass = RecipeErrorClass.TIMEOUT,
                        failedStep = stepNo,
                        detail = e.message,
                    ),
                )
            } catch (e: RecipeNetworkException) {
                return StepResult.Failed(
                    RecipeFailure(
                        errorClass = RecipeErrorClass.NETWORK,
                        failedStep = stepNo,
                        detail = e.message,
                    ),
                )
            } catch (e: IOException) {
                return StepResult.Failed(
                    RecipeFailure(
                        errorClass = RecipeErrorClass.NETWORK,
                        failedStep = stepNo,
                        detail = e.message,
                    ),
                )
            }
            val status = response.status
            if (followRedirects && status in REDIRECT_STATUSES && hops < MAX_REDIRECTS) {
                val location = response.header("Location")?.trim()
                if (!location.isNullOrBlank()) {
                    currentUrl = resolveUrl(currentUrl, location)
                    hops++
                    continue
                }
            }
            val expected = expectStatus
            if (expected != null) {
                if (status !in expected) {
                    return StepResult.Failed(
                        RecipeFailure(
                            errorClass = RecipeErrorClass.HTTP_STATUS,
                            failedStep = stepNo,
                            httpStatus = status,
                        ),
                    )
                }
            } else if (status !in 200..299 && !(status in REDIRECT_STATUSES && !followRedirects)) {
                return StepResult.Failed(
                    RecipeFailure(
                        errorClass = RecipeErrorClass.HTTP_STATUS,
                        failedStep = stepNo,
                        httpStatus = status,
                    ),
                )
            }
            return StepResult.Captured(response)
        }
    }

    /** Replace `${name}` from step outputs; null when a variable is unbound. */
    private fun substitute(
        template: String,
        outputs: Map<String, StepOutput>,
    ): String? {
        var missing = false
        val out = VAR_PATTERN.replace(template) { match ->
            val name = match.groupValues[1]
            val value = outputs[name]?.body
            if (value == null) {
                missing = true
                ""
            } else {
                value
            }
        }
        return if (missing) null else out
    }

    /** Read an extract source (`<var>.body` / `<var>.headers.<Name>`). */
    private fun resolveSource(from: String, outputs: Map<String, StepOutput>): String? {
        val parts = from.split('.')
        if (parts.size < 2) return null
        val output = outputs[parts[0]] ?: return null
        return when (parts[1]) {
            "body" -> output.body
            "headers" -> {
                if (parts.size < 3) return null
                val name = parts.drop(2).joinToString(".")
                for ((key, values) in output.headers) {
                    if (key.equals(name, ignoreCase = true)) return values.firstOrNull()
                }
                null
            }
            else -> null
        }
    }

    private fun isHttpUrl(url: String): Boolean {
        val lower = url.lowercase()
        return lower.startsWith("http://") || lower.startsWith("https://")
    }

    /** Resolve a redirect Location against the request URL. */
    private fun resolveUrl(base: String, location: String): String {
        if (location.startsWith("http://") || location.startsWith("https://")) return location
        return try {
            java.net.URL(java.net.URL(base), location).toString()
        } catch (_: Exception) {
            location
        }
    }

    /** The outcome of one HTTP step: capture it, or report the failure. */
    private sealed interface StepResult {
        data class Captured(val response: RecipeHttpResponse) : StepResult
        data class Failed(val failure: RecipeFailure) : StepResult
    }

    companion object {
        val VAR_PATTERN: Regex = Regex("\\$\\{([A-Za-z0-9_]+)\\}")
        val REDIRECT_STATUSES: Set<Int> = setOf(301, 302, 303, 307, 308)
        const val MAX_REDIRECTS: Int = 5
    }
}
