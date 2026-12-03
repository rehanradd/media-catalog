package com.raddstream.app.data.downloads

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Audit critical 9 — a download may only be marked READY when the bytes provably arrived
 * complete and as video. Every other outcome must be refused with a stated reason.
 */
class DownloadCompletionGateTest {

    @Test
    fun `a full video download passes the gate`() {
        assertNull(DownloadService.completionDefect(1_000, 1_000, "video/mp4"))
    }

    @Test
    fun `case and parameters in the content type still count as video`() {
        assertNull(DownloadService.completionDefect(500, 500, "VIDEO/H264; charset=binary"))
    }

    @Test
    fun `an empty download is refused`() {
        assertNotNull(DownloadService.completionDefect(0, 1_000, "video/mp4"))
        assertNotNull(DownloadService.completionDefect(-1, 1_000, "video/mp4"))
    }

    @Test
    fun `a partial download is refused and names the shortfall`() {
        val defect = DownloadService.completionDefect(400, 1_000, "video/mp4")
        assertEquals("Incomplete: 400 of 1000 bytes.", defect)
    }

    @Test
    fun `an unknown total cannot prove coverage and is refused`() {
        assertNotNull(DownloadService.completionDefect(400, 0, "video/mp4"))
    }

    @Test
    fun `a non-video content type is refused and names what arrived`() {
        assertEquals(
            "Unexpected content type: text/html.",
            DownloadService.completionDefect(1_000, 1_000, "text/html"),
        )
        assertEquals(
            "Unexpected content type: none.",
            DownloadService.completionDefect(1_000, 1_000, ""),
        )
    }

    @Test
    fun `emptiness outranks every other defect`() {
        assertEquals(
            "Downloaded nothing.",
            DownloadService.completionDefect(0, 0, "text/html"),
        )
    }

    // ── 3 Dec 2026 (inventory 1-2): the descriptor's total wins ──────────
    //
    // A 720p press showed a 27.5 GB total for a ~997 MB file because the
    // fetched file's Content-Range overrode the descriptor's file_size_bytes.
    // The descriptor's total is the one the viewer picked; the transport's is
    // only the fallback when the resolve named no size — and when both are
    // known and unequal, the fetched file is a different file.

    @Test
    fun `the descriptor total wins over a fetched Content-Range total`() {
        assertEquals(
            1_045_590_762L,
            DownloadService.effectiveDownloadTotal(1_045_590_762L, 27_500_000_000L),
        )
    }

    @Test
    fun `an unknown descriptor total falls back to the transport total`() {
        assertEquals(1_000L, DownloadService.effectiveDownloadTotal(0L, 1_000L))
        assertEquals(0L, DownloadService.effectiveDownloadTotal(0L, 0L))
    }

    @Test
    fun `a transport total that disagrees with the descriptor means a different file`() {
        assertTrue(DownloadService.transportTotalMismatch(1_045_590_762L, 27_500_000_000L))
        assertFalse(DownloadService.transportTotalMismatch(1_000L, 1_000L))
        assertFalse(DownloadService.transportTotalMismatch(0L, 1_000L))
        assertFalse(DownloadService.transportTotalMismatch(1_000L, 0L))
    }

    // ── 3 Dec 2026 (inventory 1-17): the completion gate rejected octet-stream ──
    //
    // Uploadflix serves .mkv files as application/octet-stream, so a 720p download
    // that arrived complete (1,045,590,762 of 1,045,590,762 bytes) was thrown away
    // at 100% — "Unexpected content type: application/octet-stream." The enqueue
    // gate already treats octet-stream as video (inventory 1-1); the completion
    // gate must agree, but only when the filename names a video file, so a .zip
    // served as octet-stream is still refused (inventory 1-16).

    @Test
    fun `octet-stream passes when the filename names a video file`() {
        val total = 1_045_590_762L
        assertNull(
            DownloadService.completionDefect(total, total, "application/octet-stream", "Doraemon the Movie 2026 [720p].mkv"),
        )
        assertNull(
            DownloadService.completionDefect(total, total, "application/octet-stream", "Doraemon the Movie 2026 [720p].mp4"),
        )
        assertNull(
            DownloadService.completionDefect(total, total, "application/octet-stream", "Title [1080p].webm"),
        )
        assertNull(
            DownloadService.completionDefect(total, total, "application/octet-stream", "Title [480p].avi"),
        )
        assertNull(
            DownloadService.completionDefect(total, total, "application/octet-stream", "Title [720p].mov"),
        )
    }

    @Test
    fun `octet-stream with parameters still passes for a video filename`() {
        assertNull(
            DownloadService.completionDefect(
                1_000, 1_000, "application/octet-stream; charset=binary", "Title [720p].mkv",
            ),
        )
    }

    @Test
    fun `octet-stream is refused when the filename is not a video file`() {
        val total = 1_045_590_762L
        assertEquals(
            "Unexpected content type: application/octet-stream.",
            DownloadService.completionDefect(total, total, "application/octet-stream", "Doraemon the Movie 2026 [720p].zip"),
        )
        assertEquals(
            "Unexpected content type: application/octet-stream.",
            DownloadService.completionDefect(total, total, "application/octet-stream", "video"),
        )
        assertEquals(
            "Unexpected content type: application/octet-stream.",
            DownloadService.completionDefect(total, total, "application/octet-stream", ""),
        )
    }

    @Test
    fun `a video filename does not rescue a non-video content type`() {
        assertEquals(
            "Unexpected content type: text/html.",
            DownloadService.completionDefect(1_000, 1_000, "text/html", "Title [720p].mkv"),
        )
        assertEquals(
            "Unexpected content type: application/x-mpegURL.",
            DownloadService.completionDefect(1_000, 1_000, "application/x-mpegURL", "Title [720p].mkv"),
        )
    }

    // ── 3 Dec 2026 (inventory 1-17): the empty-range trap ──
    //
    // A failed download can leave the row claiming bytesDownloaded == total with
    // the output deleted. Resuming it sent an empty Range ("bytes=<total>-") and
    // the host answered 416. The resume must restart from zero instead.

    @Test
    fun `a resume at the total restarts instead of sending an empty range`() {
        // The observed trap: complete offset, unmeasurable (deleted) destination.
        assertTrue(DownloadService.resumeNeedsRestart(1_045_590_762L, 1_045_590_762L, -1L))
        // The verified-complete edge: nothing left to fetch either way.
        assertTrue(DownloadService.resumeNeedsRestart(1_000L, 1_000L, 1_000L))
        // Past the total is the same empty remainder.
        assertTrue(DownloadService.resumeNeedsRestart(1_001L, 1_000L, -1L))
    }

    @Test
    fun `a partial resume still trusts an exact or unmeasurable destination`() {
        // Exact length: resume from the offset.
        assertFalse(DownloadService.resumeNeedsRestart(500L, 1_000L, 500L))
        // Unmeasurable length on a partial download: trusted, proceeds.
        assertFalse(DownloadService.resumeNeedsRestart(500L, 1_000L, -1L))
        // A mismatch still restarts.
        assertTrue(DownloadService.resumeNeedsRestart(500L, 1_000L, 400L))
        assertTrue(DownloadService.resumeNeedsRestart(500L, 1_000L, 600L))
        // Nothing downloaded: no restart decision to make.
        assertFalse(DownloadService.resumeNeedsRestart(0L, 1_000L, -1L))
    }
}
