package com.raddstream.app.viewmodel

import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.PostDetail
import com.raddstream.app.network.models.StreamResponse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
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

    // ── 3 Dec 2026 (inventory 1-21): deterministic playlist detection ───
    //
    // The descriptor's kind means different things on the server's two
    // paths: a banked hit names the link's kind ("playlist"), a live
    // resolve names the resolve method ("url"). Mime + size are the
    // reliable signals, so they decide before the file-kind short-circuit.

    @Test
    fun `an hls mime with a playlist sized total goes to the keep engine whatever kind says`() {
        assertEquals(
            KeepTarget.EngineHls,
            keepTargetFor("application/vnd.apple.mpegurl", "url", 1_157L),
        )
        assertEquals(
            KeepTarget.EngineHls,
            keepTargetFor("application/vnd.apple.mpegurl", null, 1_157L),
        )
        assertEquals(
            KeepTarget.EngineHls,
            keepTargetFor("application/x-mpegURL", "download", 1_157L),
        )
        // A file-sized total still wins — the 1-20 rule stands.
        assertEquals(
            KeepTarget.DeviceFile,
            keepTargetFor("application/vnd.apple.mpegurl", "url", 1_045_590_762L),
        )
        // A genuinely unknown total stays a device file — the 1-20 rule stands.
        assertEquals(
            KeepTarget.DeviceFile,
            keepTargetFor("application/vnd.apple.mpegurl", "url", null),
        )
    }

    // ── 3 Dec 2026 (inventory 1-21): the backup-substitution decision ───

    private fun playlistMeta(handle: String) = StreamResponse(
        success = true,
        streamHandle = handle,
        kind = "playlist",
        mimeType = "application/vnd.apple.mpegurl",
        fileSizeBytes = 1_157L,
    )

    private fun fileMeta(handle: String, size: Long = 1_045_590_762L) = StreamResponse(
        success = true,
        streamHandle = handle,
        kind = "url",
        mimeType = "application/octet-stream",
        fileSizeBytes = size,
    )

    @Test
    fun `a playlist primary with a file backup substitutes the file handle`() {
        // The 2656 case: the 720p tier's winner is the playlist link
        // 8012672 and its first backup is the file link 8012674 — the
        // download is the file, on the device-file path, in MediaStore.
        val choice = chooseKeepDownload(
            primaryHandle = "8012672",
            primaryMeta = playlistMeta("8012672"),
            backups = listOf("8012674" to fileMeta("8012674")),
        )
        assertEquals("8012674", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertEquals(1_045_590_762L, choice.sizeBytes)
        assertEquals(emptyList<String>(), choice.remainingBackups)
        assertFalse(choice.primaryResolveFailed)
    }

    @Test
    fun `a live-resolved playlist primary still substitutes its file backup`() {
        // The live resolve answers kind "url" for the playlist (no
        // playback_type) — the 1-20 guard's non-determinism. The
        // substitution still fires, because mime + size decide.
        val livePlaylist = StreamResponse(
            success = true,
            streamHandle = "8012672",
            kind = "url",
            mimeType = "application/vnd.apple.mpegurl",
            fileSizeBytes = 1_157L,
        )
        val choice = chooseKeepDownload(
            primaryHandle = "8012672",
            primaryMeta = livePlaylist,
            backups = listOf("8012674" to fileMeta("8012674")),
        )
        assertEquals("8012674", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
    }

    @Test
    fun `the first file backup wins and later backups ride along`() {
        val choice = chooseKeepDownload(
            primaryHandle = "8012672",
            primaryMeta = playlistMeta("8012672"),
            backups = listOf(
                "8012673" to playlistMeta("8012673"),
                "8012674" to fileMeta("8012674"),
                "8012675" to fileMeta("8012675", size = 900_000_000L),
            ),
        )
        assertEquals("8012674", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertEquals(listOf("8012675"), choice.remainingBackups)
    }

    @Test
    fun `a playlist primary with no file backup stays on the keep engine`() {
        // Genuine HLS-only: the keep engine is the unchanged fallback,
        // and no backup rides along — the engine has no retry failover.
        val choice = chooseKeepDownload(
            primaryHandle = "8012672",
            primaryMeta = playlistMeta("8012672"),
            backups = listOf("8012673" to playlistMeta("8012673")),
        )
        assertEquals("8012672", choice.handle)
        assertEquals(KeepTarget.EngineHls, choice.target)
        assertEquals(emptyList<String>(), choice.remainingBackups)
        assertFalse(choice.primaryResolveFailed)
    }

    @Test
    fun `a backup that substitutes a different file is skipped`() {
        // The 1-2 rule: a backup whose descriptor names a different file
        // than the one asked for is never fetched — the viewer picked
        // this rung, not the server's replacement.
        val substituted = fileMeta("8012674").copy(resolvedStreamId = "some-other-handle")
        val choice = chooseKeepDownload(
            primaryHandle = "8012672",
            primaryMeta = playlistMeta("8012672"),
            backups = listOf("8012674" to substituted),
        )
        assertEquals("8012672", choice.handle)
        assertEquals(KeepTarget.EngineHls, choice.target)
    }

    @Test
    fun `a file primary stands and every backup rides along`() {
        val choice = chooseKeepDownload(
            primaryHandle = "8012674",
            primaryMeta = fileMeta("8012674"),
            backups = listOf("8012675" to fileMeta("8012675", size = 900_000_000L)),
        )
        assertEquals("8012674", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertEquals(listOf("8012675"), choice.remainingBackups)
        assertFalse(choice.primaryResolveFailed)
    }

    @Test
    fun `a failed primary ask falls through to the device file and says so`() {
        val choice = chooseKeepDownload(
            primaryHandle = "8012672",
            primaryMeta = null,
            backups = emptyList(),
        )
        assertEquals("8012672", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertTrue(choice.primaryResolveFailed)
    }

    // ── 7 Dec 2026 (build 2817): prefer a resumable copy ───────────────
    //
    // The 720p copy's upstream (Google Drive video-downloads) ignores
    // Range: a pause restarts the whole download from zero. When a
    // runner-up copy of the same quality says resumable, the download
    // takes it instead; the non-resumable primary rides along last — a
    // download that completes beats none.

    @Test
    fun `a non-resumable file primary yields to a resumable backup`() {
        val choice = chooseKeepDownload(
            primaryHandle = "4710",
            primaryMeta = fileMeta("4710").copy(resumable = false),
            backups = listOf("4737" to fileMeta("4737", size = 890_890_071L).copy(resumable = true)),
        )
        assertEquals("4737", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertEquals(890_890_071L, choice.sizeBytes)
        assertTrue(choice.resumable)
        assertEquals(listOf("4710"), choice.remainingBackups)
    }

    @Test
    fun `a resumable file primary stands and every backup rides along`() {
        val choice = chooseKeepDownload(
            primaryHandle = "4710",
            primaryMeta = fileMeta("4710").copy(resumable = true),
            backups = listOf("4737" to fileMeta("4737", size = 890_890_071L).copy(resumable = true)),
        )
        assertEquals("4710", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertEquals(listOf("4737"), choice.remainingBackups)
    }

    @Test
    fun `a non-resumable primary with no resumable backup stands`() {
        val choice = chooseKeepDownload(
            primaryHandle = "4710",
            primaryMeta = fileMeta("4710").copy(resumable = false),
            backups = listOf("4738" to fileMeta("4738").copy(resumable = false)),
        )
        assertEquals("4710", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertEquals(listOf("4738"), choice.remainingBackups)
        assertFalse(choice.resumable)
    }

    @Test
    fun `a resumable backup that substitutes a different file is skipped`() {
        val substituted = fileMeta("4737").copy(
            resumable = true,
            resolvedStreamId = "some-other-handle",
        )
        val choice = chooseKeepDownload(
            primaryHandle = "4710",
            primaryMeta = fileMeta("4710").copy(resumable = false),
            backups = listOf("4737" to substituted),
        )
        assertEquals("4710", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertEquals(listOf("4737"), choice.remainingBackups)
    }

    // 7 Dec 2026 (flaky failed-load retry, Defect C): the server
    // substitutes routinely and names the substituted file's quality
    // (`resolved_quality`) — a 720p runner-up that resolves to a
    // different 720p file IS the file the viewer picked, so the
    // resumable preference takes it. A substitution to another quality
    // is still refused (the 3 Dec 25.59 GB 1080p-for-720p case), and
    // with no named quality — or no picked band to compare it against
    // — the old 1-2 rule stands.

    @Test
    fun `a resumable backup that substitutes the same quality file wins`() {
        val substituted = fileMeta("4737").copy(
            resumable = true,
            resolvedStreamId = "some-other-handle",
            resolvedQuality = "720p",
        )
        val choice = chooseKeepDownload(
            primaryHandle = "4710",
            primaryMeta = fileMeta("4710").copy(resumable = false),
            backups = listOf("4737" to substituted),
            band = "720p",
        )
        assertEquals("4737", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertTrue(choice.resumable)
        assertEquals(listOf("4710"), choice.remainingBackups)
    }

    @Test
    fun `a resumable backup that substitutes a different quality file is skipped`() {
        val substituted = fileMeta("4737").copy(
            resumable = true,
            resolvedStreamId = "some-other-handle",
            resolvedQuality = "1080p",
        )
        val choice = chooseKeepDownload(
            primaryHandle = "4710",
            primaryMeta = fileMeta("4710").copy(resumable = false),
            backups = listOf("4737" to substituted),
            band = "720p",
        )
        assertEquals("4710", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertEquals(listOf("4737"), choice.remainingBackups)
    }

    @Test
    fun `a playlist backup that substitutes the same quality file wins`() {
        val substituted = fileMeta("8012674").copy(
            resolvedStreamId = "some-other-handle",
            resolvedQuality = "720p",
        )
        val choice = chooseKeepDownload(
            primaryHandle = "8012672",
            primaryMeta = playlistMeta("8012672"),
            backups = listOf("8012674" to substituted),
            band = "720p",
        )
        assertEquals("8012674", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
    }

    @Test
    fun `a substitution with no picked band is skipped even when the server names its quality`() {
        val substituted = fileMeta("4737").copy(
            resumable = true,
            resolvedStreamId = "some-other-handle",
            resolvedQuality = "720p",
        )
        val choice = chooseKeepDownload(
            primaryHandle = "4710",
            primaryMeta = fileMeta("4710").copy(resumable = false),
            backups = listOf("4737" to substituted),
        )
        assertEquals("4710", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
    }

    @Test
    fun `the first resumable backup wins and the primary rides along last`() {
        val choice = chooseKeepDownload(
            primaryHandle = "4710",
            primaryMeta = fileMeta("4710").copy(resumable = false),
            backups = listOf(
                "4736" to fileMeta("4736").copy(resumable = false),
                "4737" to fileMeta("4737", size = 890_890_071L).copy(resumable = true),
                "4738" to fileMeta("4738").copy(resumable = true),
            ),
        )
        assertEquals("4737", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertEquals(listOf("4738", "4710"), choice.remainingBackups)
    }

    @Test
    fun `a resumable backup sixth in line still wins the download`() {
        // Lane 3 (7 Dec 2026): the first resumable 720p runner-up for
        // Toy Story 5 (print 4730) sits at backup index 5 of the rung —
        // two non-resumable 4710 copies, then three dead 4733 links —
        // so the decision must keep working six deep, not just three.
        // (The resolve bound itself lives in resolveKeepChoice; the
        // device re-proof verifies it end to end.)
        val choice = chooseKeepDownload(
            primaryHandle = "4710",
            primaryMeta = fileMeta("4710").copy(resumable = false),
            backups = listOf(
                "4710b" to fileMeta("4710b").copy(resumable = false),
                "4710c" to fileMeta("4710c").copy(resumable = false),
                "4733a" to null,
                "4733b" to null,
                "4733c" to null,
                "4730" to fileMeta("4730", size = 890_890_071L).copy(resumable = true),
                "4731" to fileMeta("4731").copy(resumable = true),
            ),
        )
        assertEquals("4730", choice.handle)
        assertEquals(KeepTarget.DeviceFile, choice.target)
        assertTrue(choice.resumable)
        assertEquals(listOf("4731", "4710"), choice.remainingBackups)
    }
}
