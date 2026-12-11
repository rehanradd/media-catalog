package com.raddstream.app.player

import android.net.Uri
import androidx.media3.common.PlaybackException
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.HttpDataSource
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * The cause-chain half of the rate-limit detector ([isRateLimitedError]):
 * Media3 1.3.1 carries the HTTP status on the exception itself, so the
 * chain — not the message — is what recognises a 429 when the message
 * says nothing about it.
 *
 * This class is Robolectric, not plain JVM, on purpose. Media3 1.3.1's
 * [HttpDataSource.InvalidResponseCodeException] constructors all take a
 * @NonNull [DataSpec], and [DataSpec] takes a @NonNull [Uri] — so the
 * exception cannot be built without a real Uri, and `Uri.parse` needs the
 * framework. Two plain-JVM attempts proved it in CI: `DataSpec(null)`
 * failed (run 43555494034, `Null cannot be a value of a non-null type
 * android.net.Uri`), and passing a null DataSpec failed the same way
 * (run 43557197413, `Null cannot be a value of a non-null type
 * androidx.media3.datasource.DataSpec`). The message half of the detector
 * stays in the plain-JVM [SilentFailoverTest]; only the chain half lives
 * here.
 */
@RunWith(RobolectricTestRunner::class)
class SilentFailoverCauseChainTest {

    private fun causeChainError(
        status: Int,
        headers: Map<String, List<String>> = emptyMap(),
    ): PlaybackException {
        val cause = HttpDataSource.InvalidResponseCodeException(
            status, null, null, headers,
            DataSpec(Uri.parse("https://127.0.0.1:8080/api/v1/stream?id=h-$status")),
            ByteArray(0),
        )
        return PlaybackException(
            "source error", cause,
            PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS,
        )
    }

    @Test
    fun `isRateLimitedError recognizes a 429 with Retry-After through the cause chain`() {
        // Our own redirector always answers its 429 with a Retry-After
        // (viewer.py _public_gate, §16.5): that header is what makes a
        // 429 OURS, and the machine must pause, never hop.
        val error = causeChainError(429, mapOf("Retry-After" to listOf("60")))
        assertTrue(isRateLimitedError(error))
        assertFalse(isUpstreamRateLimitedError(error))
    }

    @Test
    fun `isRateLimitedError rejects a 429 without Retry-After through the cause chain`() {
        // Inception (11 Dec 2026, build 3395): a 429 with no Retry-After
        // is the file's own host refusing after our 302, not our bucket
        // — the machine must hop to another copy, never pause.
        val error = causeChainError(429)
        assertFalse(isRateLimitedError(error))
        assertTrue(isUpstreamRateLimitedError(error))
    }

    @Test
    fun `isUpstreamRateLimitedError matches Retry-After case-insensitively`() {
        // Media3 keeps the casing the server sent; a lowercase
        // "retry-after" is still our bucket.
        val error = causeChainError(429, mapOf("retry-after" to listOf("60")))
        assertTrue(isRateLimitedError(error))
        assertFalse(isUpstreamRateLimitedError(error))
    }

    @Test
    fun `isRateLimitedError rejects a 404 through the cause chain`() {
        // The chain branch must be status-based, not "any
        // InvalidResponseCodeException": a 404 hops, it never pauses.
        assertFalse(isRateLimitedError(causeChainError(404)))
    }

    /**
     * A header map as HttpURLConnection really builds it: the status
     * line under a NULL key. Kotlin forbids `put(null, …)` on a
     * `HashMap<String, …>` (the key type is non-null), so the map is
     * built with a nullable key type and cast — the cast is unchecked
     * on purpose, because the null key is exactly the runtime shape
     * under test, and the declared `Map<String, …>` type is what the
     * production code sees.
     */
    @Suppress("UNCHECKED_CAST")
    private fun headersWithNullStatusLine(
        vararg pairs: Pair<String?, List<String>>,
    ): Map<String, List<String>> =
        java.util.HashMap<String?, List<String>>().apply {
            pairs.forEach { (key, value) -> put(key, value) }
        } as Map<String, List<String>>

    @Test
    fun `isRateLimitedError survives a null-key status line entry without Retry-After`() {
        // Revyl 3407 (11 Dec 2026): HttpURLConnection.getHeaderFields
        // stores the status line under a NULL key, and the old
        // name.equals(...) threw NPE on it inside onPlayerError — the
        // app exited instead of showing the Retry dialog. A 429 with no
        // Retry-After and a null-key status line is still upstream: hop,
        // never pause, and never throw.
        val headers = headersWithNullStatusLine(
            null to listOf("HTTP/1.1 429 Too Many Requests"),
        )
        val error = causeChainError(429, headers)
        assertFalse(isRateLimitedError(error))
        assertTrue(isUpstreamRateLimitedError(error))
    }

    @Test
    fun `isRateLimitedError finds Retry-After past a null-key status line entry`() {
        // Same null-key map, but our bucket's 429 carries Retry-After —
        // the detector must reach it instead of dying on the status
        // line. The status-line entry sorts first in
        // HttpURLConnection's map, so it is always hit before any real
        // header.
        val headers = headersWithNullStatusLine(
            null to listOf("HTTP/1.1 429 Too Many Requests"),
            "Retry-After" to listOf("60"),
        )
        val error = causeChainError(429, headers)
        assertTrue(isRateLimitedError(error))
        assertFalse(isUpstreamRateLimitedError(error))
    }
}
