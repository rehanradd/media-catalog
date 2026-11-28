package com.raddstream.app.network

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.io.IOException

/**
 * friendlyNetworkError is the only place a transport failure becomes a sentence,
 * so every branch it claims is tested here — including the branch where it must
 * stay silent and hand back the caller's own fallback wording.
 */
class ClientErrorsTest {

    private val fallback = "Something went wrong."

    @Test
    fun `cleartext refusal names the address as the problem, not the network`() {
        val error = IOException(
            "CLEARTEXT communication to 92.4.95.252 not permitted by network security policy"
        )
        val message = friendlyNetworkError(error, fallback, debugBuild = false)
        assertTrue(message, message.contains("unsecured address"))
        assertTrue(message, !message.contains("CLEARTEXT"))
    }

    @Test
    fun `unresolved host points at Settings in plain words, never an address`() {
        val message = friendlyNetworkError(UnknownHostException("example.invalid"), fallback)
        assertTrue(message, message.contains("Check the connection in Settings"))
        assertTrue(message, !message.contains("address"))
    }

    @Test
    fun `refused connection says the catalog may be offline`() {
        val message = friendlyNetworkError(ConnectException("Failed to connect /1.2.3.4:80"), fallback)
        assertTrue(message, message.contains("didn't answer"))
    }

    @Test
    fun `timeout asks for a retry rather than blame`() {
        val message = friendlyNetworkError(SocketTimeoutException(), fallback)
        assertTrue(message, message.contains("too long"))
    }

    @Test
    fun `rate limit and catalog trouble are told apart by status code`() {
        assertTrue(
            friendlyNetworkError(IOException("HTTP 429 Too Many Requests"), fallback)
                .contains("Give it a minute")
        )
        assertTrue(
            friendlyNetworkError(IOException("HTTP 503 Server Error"), fallback)
                .contains("having trouble")
        )
        assertEquals(404, httpStatus("HTTP 404 Not Found"))
        assertEquals(503, httpStatus("HTTP 503 Server Error"))
        assertEquals(null, httpStatus("timeout"))
    }

    @Test
    fun `an unclassifiable failure keeps the fallback the caller supplied`() {
        assertEquals(fallback, friendlyNetworkError(IllegalStateException("weird"), fallback))
        assertEquals(fallback, friendlyNetworkError(null, fallback))
    }

    @Test
    fun `no raw text is ever appended, even in debug builds`() {
        // Audit #14: the shipped build is a debug build, and the old debug
        // suffix showed "(HTTP 503 Service Unavailable)" to the viewer.
        val error = IOException("HTTP 503 Service Unavailable")
        val debug = friendlyNetworkError(error, fallback, debugBuild = true)
        assertEquals("The catalog is having trouble right now.", debug)
        assertTrue(debug, !debug.contains("503"))
    }

    @Test
    fun `the fallback is never doubled with raw text`() {
        val debug = friendlyNetworkError(IllegalStateException("weird"), fallback, debugBuild = true)
        assertEquals(fallback, debug)
    }

    // Diagnostics overhaul (2026-11-29, Revyl retest build 2329): the
    // outcome taxonomy — every API call classifies to exactly one
    // outcome with a human cause, so Problems can say why instead of
    // "no response".

    @Test
    fun `a socket timeout is TIMEOUT not a generic error`() {
        val outcome = classifyApiCall(null, SocketTimeoutException("Read timed out"), 8_604L)
        assertEquals(ApiOutcome.TIMEOUT, outcome)
        val cause = apiFailureCause(SocketTimeoutException("Read timed out"), null, 8_604L)
        assertTrue(cause!!, cause.contains("timed out"))
    }

    @Test
    fun `a broken socket is NETWORK_ERROR with its own cause`() {
        val failure = java.net.SocketException("Connection reset")
        assertEquals(ApiOutcome.NETWORK_ERROR, classifyApiCall(null, failure, 8_579L))
        val cause = apiFailureCause(failure, null, 8_579L)
        assertTrue(cause!!, cause.contains("connection broke"))
    }

    @Test
    fun `an unresolvable host is NETWORK_ERROR not a timeout`() {
        val failure = UnknownHostException("example.invalid")
        assertEquals(ApiOutcome.NETWORK_ERROR, classifyApiCall(null, failure, 120L))
        assertTrue(apiFailureCause(failure, null, 120L)!!.contains("didn't resolve"))
    }

    @Test
    fun `a 503 is SERVER_ERROR and a 404 is NO_DATA not an error`() {
        assertEquals(ApiOutcome.SERVER_ERROR, classifyApiCall(503, null, 90L))
        assertEquals(ApiOutcome.NO_DATA, classifyApiCall(404, null, 90L))
        assertTrue(apiFailureCause(null, 503, 90L)!!.contains("server error"))
        assertTrue(apiFailureCause(null, 404, 90L)!!.contains("nothing for this"))
    }

    @Test
    fun `an empty 200 body is NO_DATA not an error`() {
        assertEquals(ApiOutcome.NO_DATA, classifyApiCall(200, null, 90L, emptyBody = true))
        assertTrue(apiFailureCause(null, 200, 90L, emptyBody = true)!!.contains("no data"))
        // The same body with content is an ordinary OK.
        assertEquals(ApiOutcome.OK, classifyApiCall(200, null, 90L, emptyBody = false))
    }

    @Test
    fun `a slow success is SLOW and a fast success is OK with no cause`() {
        assertEquals(ApiOutcome.SLOW, classifyApiCall(200, null, 8_604L))
        assertTrue(apiFailureCause(null, 200, 8_604L)!!.contains("8604ms"))
        assertEquals(ApiOutcome.OK, classifyApiCall(200, null, 120L))
        assertEquals(null, apiFailureCause(null, 200, 120L))
    }

    @Test
    fun `the endpoint name folds ids and drops the query`() {
        assertEquals(
            "GET /api/v1/posts/{id}",
            apiEndpointName("GET", "/api/v1/posts/123?work_ref=secret-work-ref-1"),
        )
        assertEquals(
            "POST /api/v2/enrich",
            apiEndpointName("POST", "/api/v2/enrich"),
        )
        assertEquals(
            "GET /api/v1/stream",
            apiEndpointName("GET", "/api/v1/stream?id=opaque-handle-value-123"),
        )
    }

    @Test
    fun `a cause never carries the raw exception message`() {
        // The message names a host; the cause must not repeat it.
        val failure = UnknownHostException("Unable to resolve host secret-host.example.com")
        val cause = apiFailureCause(failure, null, 0L)
        assertTrue(cause!!, !cause.contains("secret-host.example.com"))
    }
}
