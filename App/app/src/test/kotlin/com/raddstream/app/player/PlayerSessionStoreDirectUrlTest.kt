package com.raddstream.app.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PlayerSessionStoreDirectUrlTest {

    @Test
    fun stagedUrlReadsBackUnderItsKey() {
        val store = PlayerSessionStore()
        val key = store.stageDirectUrl("https://cdn.example.com/movies/hero.mp4")
        assertTrue(key.startsWith("direct-"))
        assertEquals("https://cdn.example.com/movies/hero.mp4", store.peekDirectUrl(key))
    }

    @Test
    fun peekDoesNotConsume() {
        val store = PlayerSessionStore()
        val key = store.stageDirectUrl("https://cdn.example.com/movies/hero.mp4")
        store.peekDirectUrl(key)
        assertEquals("https://cdn.example.com/movies/hero.mp4", store.peekDirectUrl(key))
    }

    @Test
    fun twoStagesGetDifferentKeys() {
        val store = PlayerSessionStore()
        val first = store.stageDirectUrl("https://cdn.example.com/movies/a.mp4")
        val second = store.stageDirectUrl("https://cdn.example.com/movies/b.mp4")
        assertNotEquals(first, second)
        assertEquals("https://cdn.example.com/movies/b.mp4", store.peekDirectUrl(second))
    }

    @Test
    fun unknownKeyReadsNull() {
        val store = PlayerSessionStore()
        assertNull(store.peekDirectUrl("direct-nope"))
        assertNull(store.peekDirectUrl(null))
        assertNull(store.peekDirectUrl("   "))
    }

    @Test
    fun oldestEntryEvictedPastTheCap() {
        val store = PlayerSessionStore()
        val first = store.stageDirectUrl("https://cdn.example.com/movies/first.mp4")
        repeat(24) { i -> store.stageDirectUrl("https://cdn.example.com/movies/f$i.mp4") }
        assertNull(store.peekDirectUrl(first))
    }

    // ── Screenshot pass 5 (1 Dec 2026): the staged resume start ────────

    @Test
    fun stagedResumeStartReadsBackUnderItsHandle() {
        val store = PlayerSessionStore()
        store.stageResumeStart("handle-1", 103_000L)
        assertEquals(103_000L, store.peekResumeStart("handle-1"))
    }

    @Test
    fun resumeStartPeekDoesNotConsume() {
        val store = PlayerSessionStore()
        store.stageResumeStart("handle-1", 103_000L)
        store.peekResumeStart("handle-1")
        assertEquals(103_000L, store.peekResumeStart("handle-1"))
    }

    @Test
    fun resumeStartIgnoresBlankHandleAndNonPositivePosition() {
        val store = PlayerSessionStore()
        store.stageResumeStart("", 103_000L)
        store.stageResumeStart("handle-1", 0L)
        store.stageResumeStart("handle-2", -5L)
        assertNull(store.peekResumeStart("handle-1"))
        assertNull(store.peekResumeStart("handle-2"))
        assertNull(store.peekResumeStart(""))
        assertNull(store.peekResumeStart(null))
        assertNull(store.peekResumeStart("   "))
    }

    @Test
    fun resumeStartRestageReplaces() {
        val store = PlayerSessionStore()
        store.stageResumeStart("handle-1", 60_000L)
        store.stageResumeStart("handle-1", 103_000L)
        assertEquals(103_000L, store.peekResumeStart("handle-1"))
    }
}
