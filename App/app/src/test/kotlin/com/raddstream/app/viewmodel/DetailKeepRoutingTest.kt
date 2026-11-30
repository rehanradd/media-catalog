package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.PostDetail
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The keep-routing decision for the P0 download fix (2026-11-06): a segmented playlist
 * goes to the keep engine, which fetches segments; everything else stays a device file.
 * The rule is the engine's own link-kind mapping, so the detail screen and the engine
 * can never disagree about what HLS is.
 */
class DetailKeepRoutingTest {

    @Test
    fun `hls mime goes to the keep engine`() {
        assertEquals(KeepTarget.EngineHls, keepTargetFor("application/vnd.apple.mpegurl"))
        assertEquals(KeepTarget.EngineHls, keepTargetFor("application/x-mpegURL"))
        assertEquals(KeepTarget.EngineHls, keepTargetFor("APPLICATION/X-MPEGURL"))
    }

    @Test
    fun `progressive mime stays a device file`() {
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("video/mp4"))
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("video/x-matroska"))
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("video/webm"))
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("application/octet-stream"))
    }

    @Test
    fun `unknown mime stays a device file`() {
        assertEquals(KeepTarget.DeviceFile, keepTargetFor(null))
        assertEquals(KeepTarget.DeviceFile, keepTargetFor(""))
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("text/html"))
    }

    @Test
    fun `download work title prefers the cleaned title`() {
        assertEquals(
            "Doraemon",
            downloadWorkTitle(Post(id = 1, title = "Doraemon (2023) 720p", cleanTitle = "Doraemon")),
        )
    }

    @Test
    fun `download work title falls back to the raw title when the cleaned title is blank`() {
        // Screenshot pass 3 (30 Nov 2026): `cleanTitle ?: title` passed
        // an empty cleanTitle through as "", and the repository then
        // normalised the blank title to the literal "Video" — the
        // "Untitled download" rows on build 2484. A blank cleaned title
        // falls back to the raw title now, never to "".
        assertEquals(
            "Doraemon (2023) 720p",
            downloadWorkTitle(Post(id = 1, title = "Doraemon (2023) 720p", cleanTitle = "")),
        )
        assertEquals(
            "Doraemon (2023) 720p",
            downloadWorkTitle(Post(id = 1, title = "Doraemon (2023) 720p", cleanTitle = "   ")),
        )
        assertEquals(
            "Doraemon (2023) 720p",
            downloadWorkTitle(Post(id = 1, title = "Doraemon (2023) 720p", cleanTitle = null)),
        )
    }

    @Test
    fun `download work title falls back to Stream when there is no post`() {
        assertEquals("Stream", downloadWorkTitle(null as Post?))
        assertEquals("Stream", downloadWorkTitle(Post(id = 1, title = "", cleanTitle = "")))
    }

    @Test
    fun `download work title takes a PostDetail too`() {
        // The Detail keep call sites pass the state's post, which is a
        // PostDetail — the overload must apply the same blank-safe rule
        // (CI 46399760864: the Post-only helper did not compile there).
        assertEquals(
            "Doraemon",
            downloadWorkTitle(PostDetail(id = 1, title = "Doraemon (2023) 720p", cleanTitle = "Doraemon")),
        )
        assertEquals(
            "Doraemon (2023) 720p",
            downloadWorkTitle(PostDetail(id = 1, title = "Doraemon (2023) 720p", cleanTitle = "")),
        )
        assertEquals("Stream", downloadWorkTitle(null as PostDetail?))
    }
}
