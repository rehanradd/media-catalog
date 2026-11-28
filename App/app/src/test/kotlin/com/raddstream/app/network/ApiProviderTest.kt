package com.raddstream.app.network

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class ApiProviderTest {
    @Test
    fun `normalizes scheme and appends trailing slash`() {
        assertEquals(
            "https://api.example.test:8080/radd/",
            normalizeServerUrl(" HTTPS://api.example.test:8080/radd "),
        )
    }

    @Test
    fun `preserves a root server URL`() {
        assertEquals("http://192.168.1.5:8080/", normalizeServerUrl("http://192.168.1.5:8080"))
    }

    @Test
    fun `rejects unsupported schemes`() {
        assertThrows(IllegalArgumentException::class.java) {
            normalizeServerUrl("ftp://api.example.test")
        }
    }

    @Test
    fun `rejects a URL without a host`() {
        assertThrows(IllegalArgumentException::class.java) {
            normalizeServerUrl("https:///catalog")
        }
    }

    @Test
    fun `rejects embedded credentials and query strings`() {
        assertThrows(IllegalArgumentException::class.java) {
            normalizeServerUrl("https://user:pass@api.example.test")
        }
        assertThrows(IllegalArgumentException::class.java) {
            normalizeServerUrl("https://api.example.test?token=value")
        }
    }

    // ── certificate pinning ──────────────────────────────────────────────
    private val pins = listOf(
        "s/tdAOmUzd8syaTuqfgGvFcn6DzA5Cmb+Vby1ST+U3Y=",
        "sCkq5UWXjg+7mKu9lMhhYF5bGLsy7VI/UNW3tccdR7w=",
        "diGVwiVYbubAI3RW4hB9xU8e/CH2GnkuvVFZE8zmgzI=",
    )

    @Test
    fun `pins apply to the pin host only`() {
        val pinner = certificatePinnerFor(
            "https://raddstream.duckdns.org", "raddstream.duckdns.org", pins,
        )
        assertEquals(3, pinner?.pins?.size)
        assertTrue(pinner?.pins?.all { it.pattern == "raddstream.duckdns.org" } == true)
    }

    @Test
    fun `pins do not apply to the new default host`() {
        // The .cc default is served through Cloudflare on a different chain
        // than the duckdns Let's Encrypt pins — pinning them to it would
        // refuse its certificate outright.
        assertEquals(
            null,
            certificatePinnerFor(
                "https://radd-stream.ccwu.cc", "raddstream.duckdns.org", pins,
            ),
        )
    }

    @Test
    fun `pins do not apply to a user-chosen server`() {
        assertEquals(
            null,
            certificatePinnerFor(
                "https://my-own-catalog.example", "raddstream.duckdns.org", pins,
            ),
        )
    }

    @Test
    fun `no pins means no pinner`() {
        assertEquals(
            null,
            certificatePinnerFor(
                "https://raddstream.duckdns.org", "raddstream.duckdns.org", emptyList(),
            ),
        )
    }

    @Test
    fun `no pin host means no pinner`() {
        assertEquals(
            null,
            certificatePinnerFor("https://raddstream.duckdns.org", null, pins),
        )
    }

    @Test
    fun `a malformed pin fails at build time`() {
        assertThrows(IllegalArgumentException::class.java) {
            certificatePinnerFor(
                "https://raddstream.duckdns.org", "raddstream.duckdns.org",
                listOf("not-a-pin"),
            )
        }
    }

    @Test
    fun `in-app downloads fetch through the download endpoint, never the play redirector`() {
        // 2026-11-12 rework: the device download URL is /api/v1/download,
        // not /api/v1/stream — same 302 semantics, but the download leg
        // answers the download contract (and the play leg stays play-only).
        assertEquals(
            "https://raddstream.duckdns.org/api/v1/download?id=tok1",
            downloadRedirectUrl("https://raddstream.duckdns.org/", "tok1"),
        )
        assertEquals(
            "https://raddstream.duckdns.org/api/v1/download?id=a%2Bb%3D",
            downloadRedirectUrl("https://raddstream.duckdns.org", "a+b="),
        )
    }

    @Test
    fun `a vip pass appends to a redirector url and nothing without one`() {
        val url = streamRedirectUrl("https://raddstream.duckdns.org", "tok1")
        assertEquals(
            "https://raddstream.duckdns.org/api/v1/stream?id=tok1&vip=ABC123",
            withVipPass(url, "ABC123"),
        )
        assertEquals(url, withVipPass(url, null))
        assertEquals(url, withVipPass(url, "   "))
    }

    @Test
    fun `a vip pass starts the query on a url without one`() {
        assertEquals(
            "https://raddstream.duckdns.org/api/v1/download?vip=ABC123",
            withVipPass("https://raddstream.duckdns.org/api/v1/download", "ABC123"),
        )
    }

    @Test
    fun `a vip pass never rides the plain-http fallback redirector url`() {
        // H-4 (2026-11-24): the pass is a bearer credential and a URL query is
        // logged everywhere, so on the plain-HTTP fallback it is dropped and the
        // press answers 402 instead of leaking it. The fallback IP is the case
        // that used to append it — pinned here so it never comes back.
        val streamUrl = streamRedirectUrl("http://92.4.95.252", "tok1")
        assertEquals(streamUrl, withVipPass(streamUrl, "ABC123"))
        assertEquals(
            "http://92.4.95.252/api/v1/download",
            withVipPass("http://92.4.95.252/api/v1/download", "ABC123"),
        )
    }

    @Test
    fun `a vip pass still appends on a viewer-pointed plain-http catalog`() {
        // H-4 is fallback-scoped: a LAN catalog is not the fallback, so the
        // pass still rides there (the transport is disclosed on the account
        // screen). Only the fallback address drops it.
        assertEquals(
            "http://192.168.1.5:8080/api/v1/stream?id=tok1&vip=ABC123",
            withVipPass("http://192.168.1.5:8080/api/v1/stream?id=tok1", "ABC123"),
        )
    }
}
