package com.raddstream.app.viewmodel

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Reverse reuse (8 Dec 2026): Play on a title already on this device
 * plays the local file — no network, no resolve, instant — and a resume
 * rides along only when it names the same scope the tap is about to
 * play. The decision is pure (a map lookup + a scope match), so it is
 * tested here; the wiring (playLadder / playPrint take the shortcut
 * before any network call) is the call sites' one-line check.
 */
class DetailLocalPlayTest {

    private val downloaded = mapOf(
        "handle-720p" to "content://media/downloaded-720p.mp4",
        "handle-1080p" to "content://media/downloaded-1080p.mp4",
    )

    // ── localUriForHandle ────────────────────────────────────────────

    @Test
    fun `a downloaded handle resolves to its local file`() {
        assertEquals(
            "content://media/downloaded-720p.mp4",
            localUriForHandle(downloaded, "handle-720p"),
        )
    }

    @Test
    fun `a handle with no download has no local file`() {
        assertNull(localUriForHandle(downloaded, "handle-480p"))
        assertNull(localUriForHandle(emptyMap(), "handle-720p"))
    }

    @Test
    fun `a blank stored uri is not a file`() {
        assertNull(localUriForHandle(mapOf("handle-720p" to "   "), "handle-720p"))
    }

    @Test
    fun `a 720p file never answers a 1080p tap`() {
        // The map is handle-keyed: each quality is its own handle, so a
        // tap on a quality that was never downloaded streams it instead
        // of playing the wrong picture.
        assertNull(localUriForHandle(mapOf("handle-720p" to "content://media/x.mp4"), "handle-1080p"))
    }

    // ── localPlayStartMs ─────────────────────────────────────────────

    @Test
    fun `a movie resume applies to a movie tap`() {
        val resume = ResumePoint(season = 0, episode = 0, positionMs = 197_000L, durationMs = 600_000L)
        assertEquals(197_000L, localPlayStartMs(resume, null, null))
    }

    @Test
    fun `a movie resume does not move an episode tap`() {
        val resume = ResumePoint(season = 0, episode = 0, positionMs = 197_000L, durationMs = 600_000L)
        assertEquals(0L, localPlayStartMs(resume, 1, 3))
    }

    @Test
    fun `an episode resume applies to its own episode only`() {
        val resume = ResumePoint(season = 1, episode = 3, positionMs = 420_000L, durationMs = 2_700_000L)
        assertEquals(420_000L, localPlayStartMs(resume, 1, 3))
        assertEquals(0L, localPlayStartMs(resume, 1, 4))
        assertEquals(0L, localPlayStartMs(resume, 2, 3))
    }

    @Test
    fun `no resume starts at zero`() {
        assertEquals(0L, localPlayStartMs(null, null, null))
        assertEquals(0L, localPlayStartMs(null, 1, 3))
    }

    // ── PlayLocal carries the start position ─────────────────────────

    @Test
    fun `PlayLocal defaults to the beginning and carries a resume when given`() {
        assertEquals(0L, DetailNavigationEvent.PlayLocal("uri", "Title").startMs)
        assertEquals(
            197_000L,
            DetailNavigationEvent.PlayLocal("uri", "Title", 197_000L).startMs,
        )
    }
}
