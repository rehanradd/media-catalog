package com.raddstream.app.data.downloads

import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import okhttp3.Call
import okhttp3.Callback
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Timeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/**
 * 7 Dec 2026 (flaky failed-load retry): the single connection's first
 * request used to get NO retry — one dropped connection failed the whole
 * download at 0 bytes (the build-2829 device proof: second tap, row
 * Queued at 0% then FAILED). The first fetch retries a transient failure
 * the way a segment fetch already does; a dead source (404/410) and a
 * refused host (403) still fail at once, and a pause still cancels.
 */
class DownloadFirstFetchRetryTest {

    /** A Call whose execute() answers from a script, once per call. */
    private class ScriptedCall(private val script: () -> Response) : Call {
        override fun request(): Request =
            Request.Builder().url("https://host.test/file").build()

        override fun execute(): Response = script()

        override fun enqueue(responseCallback: Callback) =
            throw UnsupportedOperationException()

        override fun cancel() = Unit
        override fun isExecuted() = true
        override fun isCanceled() = false
        override fun timeout() = Timeout.NONE
        override fun clone(): Call = this
    }

    private fun response(code: Int): Response =
        Response.Builder()
            .request(Request.Builder().url("https://host.test/file").build())
            .protocol(Protocol.HTTP_1_1).code(code).message("HTTP $code")
            .body(ByteArray(0).toResponseBody(null))
            .build()

    @Test
    fun `a twice-dropped first fetch retries and returns the response`() = runBlocking {
        var calls = 0
        val (call, answer) = executeFirstFetchWithRetry(
            newCall = {
                calls++
                if (calls <= 2) ScriptedCall { throw IOException("connection dropped") }
                else ScriptedCall { response(200) }
            },
            backoffMs = { 0L },
        )
        assertEquals(3, calls)
        assertEquals(200, answer.code)
        assertTrue(answer.isSuccessful)
        answer.close()
        assertTrue(call is ScriptedCall)
    }

    @Test
    fun `a first fetch that never answers throws after the retry budget`() = runBlocking {
        var calls = 0
        try {
            executeFirstFetchWithRetry(
                newCall = {
                    calls++
                    ScriptedCall { throw IOException("connection dropped") }
                },
                backoffMs = { 0L },
            )
            fail("a dead first fetch must throw")
        } catch (e: IOException) {
            assertEquals("connection dropped", e.message)
        }
        assertEquals(1 + MAX_SEGMENT_RETRIES, calls)
    }

    @Test
    fun `a 404 first fetch fails at once without retrying`() = runBlocking {
        var calls = 0
        try {
            executeFirstFetchWithRetry(
                newCall = {
                    calls++
                    ScriptedCall { response(404) }
                },
                backoffMs = { 0L },
            )
            fail("a 404 first fetch must throw")
        } catch (e: DownloadHttpException) {
            assertEquals(404, e.code)
        }
        assertEquals(1, calls)
    }

    @Test
    fun `a 500 first fetch retries and returns the response`() = runBlocking {
        var calls = 0
        val (_, answer) = executeFirstFetchWithRetry(
            newCall = {
                calls++
                if (calls <= 2) ScriptedCall { response(500) } else ScriptedCall { response(200) }
            },
            backoffMs = { 0L },
        )
        assertEquals(3, calls)
        assertEquals(200, answer.code)
        answer.close()
    }

    @Test
    fun `a cancelled first fetch throws cancellation at once`() = runBlocking {
        var calls = 0
        try {
            executeFirstFetchWithRetry(
                newCall = {
                    calls++
                    ScriptedCall { throw CancellationException("paused") }
                },
                backoffMs = { 0L },
            )
            fail("a cancelled first fetch must throw CancellationException")
        } catch (e: CancellationException) {
            assertEquals("paused", e.message)
        }
        assertEquals(1, calls)
    }

    @Test
    fun `isTransientHttpCode retries 429 and 5xx only`() {
        assertTrue(isTransientHttpCode(429))
        assertTrue(isTransientHttpCode(500))
        assertTrue(isTransientHttpCode(502))
        assertTrue(isTransientHttpCode(503))
        assertTrue(!isTransientHttpCode(200))
        assertTrue(!isTransientHttpCode(400))
        assertTrue(!isTransientHttpCode(403))
        assertTrue(!isTransientHttpCode(404))
        assertTrue(!isTransientHttpCode(410))
    }
}
