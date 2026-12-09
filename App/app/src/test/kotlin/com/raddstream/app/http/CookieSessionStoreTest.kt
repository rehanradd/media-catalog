package com.raddstream.app.http

import okhttp3.Request
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * G1 (9 Dec 2026): the per-host in-memory cookie session — the cap,
 * the expiry pruning, the domain matching, and the rule that a
 * stream's own Cookie always wins over the session's.
 */
class CookieSessionStoreTest {

    @Test
    fun `caps at 128 cookies and evicts the oldest first`() {
        var now = 1_000L
        val store = CookieSessionStore(nowMillis = { now })
        for (i in 0 until 130) {
            store.storeFromSetCookie(
                "https://host.example/",
                listOf("c$i=v$i; Max-Age=3600"),
            )
            now += 1
        }
        assertEquals(CookieSessionStore.MAX_COOKIES, store.size())
        // The two oldest are gone; the newest survive.
        val cookies = store.cookiesFor("https://host.example/") ?: ""
        assertTrue("c0 must be evicted", "c0=" !in cookies)
        assertTrue("c1 must be evicted", "c1=" !in cookies)
        assertTrue("c129 must survive", "c129=v129" in cookies)
    }

    @Test
    fun `prunes expired cookies on read and on write`() {
        var now = 1_000L
        val store = CookieSessionStore(nowMillis = { now })
        store.storeFromSetCookie(
            "https://host.example/",
            listOf("short=lived; Max-Age=10", "long=lived; Max-Age=3600"),
        )
        assertEquals(2, store.size())
        now += 11_000L // the short cookie is 1s past its expiry
        assertEquals("long=lived", store.cookiesFor("https://host.example/"))
        assertEquals(1, store.size())
    }

    @Test
    fun `an expired Set-Cookie deletes the stored cookie of the same name`() {
        val store = CookieSessionStore(nowMillis = { 1_000L })
        store.storeFromSetCookie("https://host.example/", listOf("sess=abc; Max-Age=3600"))
        assertEquals("sess=abc", store.cookiesFor("https://host.example/"))
        store.storeFromSetCookie("https://host.example/", listOf("sess=gone; Max-Age=0"))
        assertNull(store.cookiesFor("https://host.example/"))
        assertEquals(0, store.size())
    }

    @Test
    fun `matches the host and its subdomains but never a stranger`() {
        val store = CookieSessionStore(nowMillis = { 1_000L })
        store.storeFromSetCookie(
            "https://sub.host.example/",
            listOf("a=1; Domain=.host.example; Max-Age=3600"),
        )
        assertEquals("a=1", store.cookiesFor("https://host.example/"))
        assertEquals("a=1", store.cookiesFor("https://other.host.example/"))
        assertNull(store.cookiesFor("https://evilhost.example/"))
        assertNull(store.cookiesFor("https://host.example.evil.com/"))
    }

    @Test
    fun `refuses a cookie whose Domain names a host the response did not come from`() {
        val store = CookieSessionStore(nowMillis = { 1_000L })
        store.storeFromSetCookie(
            "https://host.example/",
            listOf("a=1; Domain=.other.example; Max-Age=3600"),
        )
        assertEquals(0, store.size())
        assertNull(store.cookiesFor("https://other.example/"))
    }

    @Test
    fun `a Secure cookie is never sent over plain http`() {
        val store = CookieSessionStore(nowMillis = { 1_000L })
        store.storeFromSetCookie(
            "https://host.example/",
            listOf("sec=1; Secure; Max-Age=3600", "plain=2; Max-Age=3600"),
        )
        // Both cookies share one creation instant, so the join order is
        // unspecified — compare as sets, not as a string.
        assertEquals(
            setOf("sec=1", "plain=2"),
            store.cookiesFor("https://host.example/")?.split("; ")?.toSet(),
        )
        assertEquals("plain=2", store.cookiesFor("http://host.example/"))
    }

    @Test
    fun `applyPerItemHeaders injects the session cookie only when the stream carries none`() {
        val store = CookieSessionStore(nowMillis = { 1_000L })
        store.storeFromSetCookie("https://host.example/", listOf("sess=abc; Max-Age=3600"))
        val withoutOwn = Request.Builder().url("https://host.example/file.mp4")
            .applyPerItemHeaders(mapOf("Referer" to "https://host.example/"), "https://host.example/file.mp4", store)
            .build()
        assertEquals("sess=abc", withoutOwn.header("Cookie"))
        assertEquals("https://host.example/", withoutOwn.header("Referer"))

        val withOwn = Request.Builder().url("https://host.example/file.mp4")
            .applyPerItemHeaders(
                mapOf("Cookie" to "mine=1", "Referer" to "https://host.example/"),
                "https://host.example/file.mp4",
                store,
            )
            .build()
        assertEquals("mine=1", withOwn.header("Cookie"))
    }

    @Test
    fun `applyPerItemHeaders sends nothing to a loopback address`() {
        val store = CookieSessionStore(nowMillis = { 1_000L })
        store.storeFromSetCookie("https://host.example/", listOf("sess=abc; Max-Age=3600"))
        val request = Request.Builder().url("http://127.0.0.1:8899/file.mp4")
            .applyPerItemHeaders(mapOf("Referer" to "https://host.example/"), "http://127.0.0.1:8899/file.mp4", store)
            .build()
        assertNull(request.header("Referer"))
        assertNull(request.header("Cookie"))
    }
}
