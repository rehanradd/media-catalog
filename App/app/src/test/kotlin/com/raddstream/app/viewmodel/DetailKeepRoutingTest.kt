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

    // ── 3 Dec 2026 (inventory 1-20): the routing guard ──────────────────
    //
    // A mime alone routed a file link with an mpegurl mime to the keep
    // engine, which stored HLS segments the player cannot open as a local
    // file while the device-file path's gates never ran. The descriptor's
    // kind and file_size now decide: a file stays a device file even when
    // the mime says mpegurl; only a genuine playlist goes to the engine.

    @Test
    fun `hls mime with a file kind stays a device file`() {
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("application/vnd.apple.mpegurl", "file", null))
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("application/vnd.apple.mpegurl", "url", null))
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("application/x-mpegURL", "download", null))
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("application/vnd.apple.mpegurl", "direct", null))
    }

    @Test
    fun `playlist kind with mpegurl goes to the keep engine`() {
        // The Doraemon 720p playlist link: kind "playlist", 1,157 bytes.
        assertEquals(KeepTarget.EngineHls, keepTargetFor("application/vnd.apple.mpegurl", "playlist", 1_157L))
        assertEquals(KeepTarget.EngineHls, keepTargetFor("application/vnd.apple.mpegurl", "playlist", null))
    }

    @Test
    fun `hls mime with a large file size stays a device file`() {
        // The Doraemon 720p file is 1,045,590,762 bytes; a playlist manifest
        // is never that large, so a file-sized total names a file even when
        // the mime says mpegurl.
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("application/vnd.apple.mpegurl", null, 1_045_590_762L))
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("application/vnd.apple.mpegurl", "file", 1_045_590_762L))
        // A playlist kind with a file-sized total is contradictory data —
        // the content is a file, so the gated device-file path wins.
        assertEquals(KeepTarget.DeviceFile, keepTargetFor("application/vnd.apple.mpegurl", "playlist", 1_045_590_762L))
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
