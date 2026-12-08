package com.raddstream.app.data.probe

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The outcome classifier (design §1), pinned without a socket: a status
 * code, a MIME type and a body head always yield the same verdict.
 */
class ProbeOutcomeClassifierTest {

    @Test
    fun `404 is a hard failure with a stable http code`() {
        val verdict = classifyProbe(ProbeObservation(httpStatus = 404))
        assertFalse(verdict.ok)
        assertEquals("http_404", verdict.error)
        assertEquals(404, verdict.httpStatus)
    }

    @Test
    fun `410 and 451 are hard failures too`() {
        assertEquals("http_410", classifyProbe(ProbeObservation(httpStatus = 410)).error)
        assertEquals("http_451", classifyProbe(ProbeObservation(httpStatus = 451)).error)
    }

    @Test
    fun `other 4xx are hard failures`() {
        assertEquals("http_418", classifyProbe(ProbeObservation(httpStatus = 418)).error)
    }

    @Test
    fun `5xx is a flaky failure, never dead`() {
        val verdict = classifyProbe(ProbeObservation(httpStatus = 503))
        assertFalse(verdict.ok)
        assertEquals("http_503", verdict.error)
    }

    @Test
    fun `403 and 429 are neutral - the sample still names its status, the server owns the verdict`() {
        assertEquals("http_403", classifyProbe(ProbeObservation(httpStatus = 403)).error)
        assertEquals("http_429", classifyProbe(ProbeObservation(httpStatus = 429)).error)
        assertFalse(classifyProbe(ProbeObservation(httpStatus = 403)).ok)
    }

    @Test
    fun `transport failures keep their stable code and no status`() {
        assertEquals("timeout", classifyProbe(ProbeObservation(transportError = "timeout")).error)
        assertEquals("dns", classifyProbe(ProbeObservation(transportError = "dns")).error)
        assertEquals("tls", classifyProbe(ProbeObservation(transportError = "tls")).error)
        assertEquals("conn_reset", classifyProbe(ProbeObservation(transportError = "conn_reset")).error)
        assertEquals(0, classifyProbe(ProbeObservation(transportError = "timeout")).httpStatus)
    }

    @Test
    fun `200 with a video MIME is a success`() {
        val verdict = classifyProbe(
            ProbeObservation(httpStatus = 200, contentType = "video/mp4", fullFileSize = 900_000_000L),
        )
        assertTrue(verdict.ok)
        assertTrue(verdict.streamable)
        assertTrue(verdict.downloadable)
        assertEquals("progressive", verdict.protocol)
        assertEquals("", verdict.error)
        assertEquals(900_000_000L, verdict.sizeBytes)
    }

    @Test
    fun `HLS and DASH playlist MIMEs name their protocol`() {
        val hls = classifyProbe(ProbeObservation(httpStatus = 200, contentType = "application/x-mpegurl"))
        assertTrue(hls.ok)
        assertEquals("hls", hls.protocol)
        val dash = classifyProbe(ProbeObservation(httpStatus = 200, contentType = "application/dash+xml"))
        assertTrue(dash.ok)
        assertEquals("dash", dash.protocol)
    }

    @Test
    fun `206 with a Content-Range total is a success even without a video MIME`() {
        val verdict = classifyProbe(
            ProbeObservation(httpStatus = 206, contentType = "application/octet-stream", rangeTotal = 50_000_000L, fullFileSize = 50_000_000L, bodyBytesRead = 8192),
        )
        assertTrue(verdict.ok)
        assertEquals(50_000_000L, verdict.sizeBytes)
    }

    @Test
    fun `a Range slice length is never banked as a file size`() {
        val verdict = classifyProbe(
            ProbeObservation(httpStatus = 206, contentType = "video/mp4", rangeTotal = 8192L, fullFileSize = 8192L, bodyBytesRead = 8192),
        )
        assertTrue(verdict.ok)
        assertEquals(0L, verdict.sizeBytes)
    }

    @Test
    fun `a 2xx HTML body is not_media`() {
        val verdict = classifyProbe(
            ProbeObservation(
                httpStatus = 200, contentType = "text/html; charset=utf-8",
                bodyHead = "<html><head><title>Watch</title></head></html>".toByteArray(),
                bodyBytesRead = 48,
            ),
        )
        assertFalse(verdict.ok)
        assertEquals("not_media", verdict.error)
        assertEquals("html_page", verdict.protocol)
    }

    @Test
    fun `a 2xx empty body is empty_body`() {
        val verdict = classifyProbe(ProbeObservation(httpStatus = 200, bodyBytesRead = 0))
        assertFalse(verdict.ok)
        assertEquals("empty_body", verdict.error)
    }

    @Test
    fun `parking markers in the first 4KB are parked, never dead`() {
        val body = "<html><head><title>This domain is parked</title></head></html>".toByteArray()
        val verdict = classifyProbe(
            ProbeObservation(httpStatus = 200, contentType = "text/html", bodyHead = body, bodyBytesRead = body.size.toLong()),
        )
        assertFalse(verdict.ok)
        assertEquals("parked", verdict.error)
    }

    @Test
    fun `a parking page is parked even when the MIME looks like video`() {
        val body = "Buy this domain - sedo parking".toByteArray()
        val verdict = classifyProbe(
            ProbeObservation(httpStatus = 200, contentType = "video/mp4", bodyHead = body, bodyBytesRead = body.size.toLong()),
        )
        assertEquals("parked", verdict.error)
    }

    @Test
    fun `a Cloudflare challenge page is not parked`() {
        // The challenge markers are deliberately absent from
        // PARKED_BODY_MARKERS: a challenge is "blocked", never "parked".
        val body = "<html><title>Just a moment...</title>verify you are human</html>".toByteArray()
        val verdict = classifyProbe(
            ProbeObservation(httpStatus = 200, contentType = "text/html", bodyHead = body, bodyBytesRead = body.size.toLong()),
        )
        assertEquals("not_media", verdict.error)
    }

    @Test
    fun `Accept-Ranges and CORS headers are recorded on a success`() {
        val verdict = classifyProbe(
            ProbeObservation(
                httpStatus = 200, contentType = "video/mp4",
                acceptsRanges = true, corsOpen = true,
            ),
        )
        assertTrue(verdict.resumable)
        assertTrue(verdict.corsOpen)
    }

    @Test
    fun `every marker in the list is matched case-insensitively`() {
        for (marker in PARKED_BODY_MARKERS) {
            val body = "xx ${marker.uppercase()} yy".toByteArray()
            assertEquals("parked for $marker", "parked", classifyProbe(
                ProbeObservation(httpStatus = 200, contentType = "text/html", bodyHead = body, bodyBytesRead = body.size.toLong()),
            ).error)
        }
    }
}
