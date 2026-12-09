package com.raddstream.app.http

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * G1 (9 Dec 2026): the shared header helpers — the sanitiser every
 * request path runs through, the merge rule, and the tiny JSON codec
 * the header registry / ledger persists through.
 */
class HttpHeadersTest {

    @Test
    fun `sanitize drops forbidden hop-by-hop names and blank entries`() {
        val out = HttpHeaders.sanitize(
            mapOf(
                "Referer" to "https://example.com/",
                "Host" to "upstream.example",
                "Range" to "bytes=0-0",
                "Content-Length" to "12",
                "  " to "blank-name",
                "X-Ok" to "   ",
                "Origin" to "https://example.com",
            ),
        )
        assertEquals(
            mapOf("Referer" to "https://example.com/", "Origin" to "https://example.com"),
            out,
        )
    }

    @Test
    fun `sanitize trims names and values and keeps the server casing`() {
        val out = HttpHeaders.sanitize(mapOf("  Referer " to "  https://example.com/  "))
        assertEquals(mapOf("Referer" to "https://example.com/"), out)
    }

    @Test
    fun `merge lets a later layer win case-insensitively and keeps its casing`() {
        val out = HttpHeaders.merge(
            mapOf("Referer" to "https://first.example/"),
            mapOf("referer" to "https://second.example/", "Origin" to "https://second.example"),
        )
        assertEquals(
            mapOf("referer" to "https://second.example/", "Origin" to "https://second.example"),
            out,
        )
    }

    @Test
    fun `hasCookie sees any casing`() {
        assertTrue(HttpHeaders.hasCookie(mapOf("cookie" to "a=b")))
        assertTrue(HttpHeaders.hasCookie(mapOf("Cookie" to "a=b")))
        assertFalse(HttpHeaders.hasCookie(mapOf("Referer" to "https://example.com/")))
        assertFalse(HttpHeaders.hasCookie(emptyMap()))
    }

    @Test
    fun `isLoopbackUrl names only this device`() {
        assertTrue(HttpHeaders.isLoopbackUrl("http://127.0.0.1:8899/file.mp4"))
        assertTrue(HttpHeaders.isLoopbackUrl("http://localhost:8899/file.mp4"))
        assertTrue(HttpHeaders.isLoopbackUrl("http://127.0.0.1/file.mp4"))
        // Any full 127/8 quad is loopback, not just .0.0.1.
        assertTrue(HttpHeaders.isLoopbackUrl("http://127.0.0.2/file.mp4"))
        assertFalse(HttpHeaders.isLoopbackUrl("https://raddstream.duckdns.org/api/v1/stream?id=x"))
        assertFalse(HttpHeaders.isLoopbackUrl("https://127.0.0.1.evil.example/file.mp4"))
        assertFalse(HttpHeaders.isLoopbackUrl("not a url"))
    }

    @Test
    fun `json codec round-trips and never throws on malformed input`() {
        val headers = mapOf("Referer" to "https://example.com/", "Origin" to "https://example.com")
        assertEquals(headers, HttpHeaders.fromJson(HttpHeaders.toJson(headers)))
        assertEquals("{}", HttpHeaders.toJson(emptyMap()))
        assertEquals(emptyMap<String, String>(), HttpHeaders.fromJson(null))
        assertEquals(emptyMap<String, String>(), HttpHeaders.fromJson(""))
        assertEquals(emptyMap<String, String>(), HttpHeaders.fromJson("not json"))
        assertEquals(emptyMap<String, String>(), HttpHeaders.fromJson("{\"Referer\":}"))
    }
}
