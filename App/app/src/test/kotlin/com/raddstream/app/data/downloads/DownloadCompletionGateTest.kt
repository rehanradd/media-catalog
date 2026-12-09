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

    // ── Lane 3 (7 Dec 2026): the resume-time switch gate ──
    //
    // The switch only ran on a segmented fallback, and a resume with
    // bytes and no journal never runs one — so the 2820 device proof
    // restarted every resume from near zero. The service now tries the
    // switch on exactly this resume: no fallback ran, bytes are already
    // on disk, and runner-ups exist.

    @Test
    fun `a resume with bytes and backups and no fallback may try the switch`() {
        assertTrue(DownloadService.shouldAttemptResumeSwitch(false, 623_000_000L, listOf("b1")))
    }

    @Test
    fun `a resume after a fallback never tries the switch twice`() {
        assertFalse(DownloadService.shouldAttemptResumeSwitch(true, 623_000_000L, listOf("b1")))
    }

    @Test
    fun `a fresh download and a row with no backups never try the switch`() {
        assertFalse(DownloadService.shouldAttemptResumeSwitch(false, 0L, listOf("b1")))
        assertFalse(DownloadService.shouldAttemptResumeSwitch(false, 623_000_000L, emptyList()))
    }

    // ── 3 Dec 2026 (inventory 1-18): the container sniff ──
    //
    // The completion gate trusted byte counts and the Content-Type header
    // only, so a stale/corrupt temp file resumed from a persisted journal
    // was marked READY and ExoPlayer failed to parse it on local Play
    // (build 2652, Doraemon 720p). The saved file's first bytes must be a
    // video container. The sniff accepts ANY known container and is never
    // keyed off the filename extension — the filename is mime-derived, so
    // the real Doraemon file is a Matroska file saved as ".mp4".

    @Test
    fun `an EBML head passes — a Matroska file named dot-mp4 included`() {
        // Matroska (.mkv) and WebM share the 1A 45 DF A3 magic. The sniff
        // takes only the bytes, never the filename: the real Doraemon file
        // is a Matroska file saved as ".mp4" (octet-stream → extensionFor
        // "mp4"), and an extension-keyed check would reject it — the very
        // file 1-17 fixed.
        val ebml = byteArrayOf(
            0x1A, 0x45, 0xDF.toByte(), 0xA3.toByte(),
            0x42, 0x82.toByte(), 0x84.toByte(), 0x01,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        )
        assertTrue(DownloadService.containerHeadLooksLikeVideo(ebml))
    }

    @Test
    fun `an ftyp head passes for mp4 and mov`() {
        // ISO base media file format: a 4-byte box size, then "ftyp".
        val mp4 = byteArrayOf(0, 0, 0, 24) + "ftypisom".toByteArray()
        assertTrue(DownloadService.containerHeadLooksLikeVideo(mp4))
        // Some .mov files start with a "wide" box instead of "ftyp".
        val mov = byteArrayOf(0, 0, 0, 8) + "wide".toByteArray()
        assertTrue(DownloadService.containerHeadLooksLikeVideo(mov))
    }

    @Test
    fun `a RIFF AVI head passes`() {
        val avi = "RIFF".toByteArray() + byteArrayOf(0, 0, 0, 0) + "AVI ".toByteArray()
        assertTrue(DownloadService.containerHeadLooksLikeVideo(avi))
    }

    @Test
    fun `an HTML ZIP empty short or random head fails the sniff`() {
        assertFalse(DownloadService.containerHeadLooksLikeVideo("<!DOCTYPE html>".toByteArray()))
        assertFalse(DownloadService.containerHeadLooksLikeVideo("<html><head>".toByteArray()))
        // A .zip served as a download is not a video container.
        assertFalse(DownloadService.containerHeadLooksLikeVideo(byteArrayOf(0x50, 0x4B, 0x03, 0x04)))
        // Empty and too-short heads prove nothing.
        assertFalse(DownloadService.containerHeadLooksLikeVideo(byteArrayOf()))
        assertFalse(DownloadService.containerHeadLooksLikeVideo(byteArrayOf(0x1A, 0x45, 0xDF.toByte())))
        // Random bytes, and a head that only looks like a container in the wrong place.
        assertFalse(
            DownloadService.containerHeadLooksLikeVideo(
                byteArrayOf(0x12, 0x34, 0x56, 0x78, 0, 0, 0, 0, 0, 0, 0, 0),
            ),
        )
        assertFalse(DownloadService.containerHeadLooksLikeVideo("ftypisom".toByteArray()))
    }

    @Test
    fun `a saved length that disagrees with the total fails the save`() {
        assertTrue(DownloadService.savedLengthMismatch(1_000L, 1_045_590_762L))
        assertTrue(DownloadService.savedLengthMismatch(0L, 1_000L))
        assertFalse(DownloadService.savedLengthMismatch(1_045_590_762L, 1_045_590_762L))
        // Unmeasurable (-1) is trusted — the same rule the resume path uses.
        assertFalse(DownloadService.savedLengthMismatch(-1L, 1_045_590_762L))
    }

    // ── 3 Dec 2026 (inventory 1-20): the single path's saved-length check ──
    //
    // The segmented merge already verified the saved length (1-18); the single
    // path trusted its byte counter, so a file that landed short on disk could
    // still read READY. The single path now runs the same check as one pure
    // decision, in order: byte-count/content-type, container sniff, saved length.

    @Test
    fun `a single download whose saved length disagrees with the total fails the save`() {
        val ebml = byteArrayOf(
            0x1A, 0x45, 0xDF.toByte(), 0xA3.toByte(),
            0x42, 0x82.toByte(), 0x84.toByte(), 0x01,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        )
        val total = 1_045_590_762L
        val failure = DownloadService.singlePathGateFailure(
            downloaded = total, total = total, contentType = "video/mp4",
            fileName = "Doraemon [720p].mp4", headBytes = ebml, savedLength = 1_000L,
        )
        assertNotNull(failure)
        assertEquals(DeviceDownloadErrorKind.SAVE_FAILED, failure?.kind)
        assertEquals("Saved file is 1000 of 1045590762 bytes.", failure?.message)
    }

    @Test
    fun `a single download whose saved length matches the total passes the gate`() {
        val ebml = byteArrayOf(
            0x1A, 0x45, 0xDF.toByte(), 0xA3.toByte(),
            0x42, 0x82.toByte(), 0x84.toByte(), 0x01,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        )
        val total = 1_045_590_762L
        assertNull(
            DownloadService.singlePathGateFailure(
                downloaded = total, total = total, contentType = "video/mp4",
                fileName = "Doraemon [720p].mp4", headBytes = ebml, savedLength = total,
            ),
        )
        // An unmeasurable saved length is trusted, as in the merge.
        assertNull(
            DownloadService.singlePathGateFailure(
                downloaded = total, total = total, contentType = "video/mp4",
                fileName = "Doraemon [720p].mp4", headBytes = ebml, savedLength = -1L,
            ),
        )
    }

    @Test
    fun `the single path gate still refuses a bad container before the length check`() {
        // The sniff outranks the length check: a non-video head fails as
        // INCOMPLETE_FILE even when the saved length also disagrees.
        val failure = DownloadService.singlePathGateFailure(
            downloaded = 1_000L, total = 1_000L, contentType = "video/mp4",
            fileName = "Title.mp4", headBytes = "not a video".toByteArray(), savedLength = 500L,
        )
        assertNotNull(failure)
        assertEquals(DeviceDownloadErrorKind.INCOMPLETE_FILE, failure?.kind)
        assertEquals("Saved file is not a playable video.", failure?.message)
    }

    // ── 9 Dec 2026 (unknown-size completion, G6) ──
    //
    // A host that never reports a size used to fail the gate forever:
    // "Server did not report a size, so completeness cannot be
    // verified." — bytes moving at 0% until the viewer gave up. A
    // transfer whose read loop reached a clean end of stream proves
    // completeness without a declared total (a dropped connection or
    // truncated body throws instead of ending cleanly), together with
    // the playable content type and the container sniff the gate
    // already runs. The sized-download guards below do not move: a
    // download WITH a size still goes through them unchanged.

    @Test
    fun `an unknown total that ended cleanly passes the gate as video`() {
        assertNull(
            DownloadService.completionDefect(
                450_000_000L, 0L, "video/mp4",
                streamEndedCleanly = true,
            ),
        )
        assertNull(
            DownloadService.completionDefect(
                450_000_000L, -1L, "application/octet-stream", "Title [720p].mkv",
                streamEndedCleanly = true,
            ),
        )
    }

    @Test
    fun `an unknown total without a clean end is still refused`() {
        // The default call — no clean-EOF proof — keeps the old refusal
        // word for word, so every caller that cannot prove a clean end
        // (the segmented merge, a mid-transfer check) behaves as before.
        assertEquals(
            "Server did not report a size, so completeness cannot be verified.",
            DownloadService.completionDefect(400, 0, "video/mp4"),
        )
        assertEquals(
            "Server did not report a size, so completeness cannot be verified.",
            DownloadService.completionDefect(400, 0, "video/mp4", streamEndedCleanly = false),
        )
    }

    @Test
    fun `a clean end does not rescue an empty download or a non-video type`() {
        assertEquals(
            "Downloaded nothing.",
            DownloadService.completionDefect(0, 0, "video/mp4", streamEndedCleanly = true),
        )
        assertEquals(
            "Unexpected content type: text/html.",
            DownloadService.completionDefect(450_000_000L, 0, "text/html", streamEndedCleanly = true),
        )
    }

    @Test
    fun `the single path gate passes an unknown total whose saved length matches the bytes written`() {
        val ebml = byteArrayOf(
            0x1A, 0x45, 0xDF.toByte(), 0xA3.toByte(),
            0x42, 0x82.toByte(), 0x84.toByte(), 0x01,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        )
        val downloaded = 450_000_000L
        assertNull(
            DownloadService.singlePathGateFailure(
                downloaded = downloaded, total = 0L, contentType = "video/mp4",
                fileName = "Title [720p].mp4", headBytes = ebml, savedLength = downloaded,
                streamEndedCleanly = true,
            ),
        )
        // An unmeasurable saved length is trusted, as with a known total.
        assertNull(
            DownloadService.singlePathGateFailure(
                downloaded = downloaded, total = 0L, contentType = "video/mp4",
                fileName = "Title [720p].mp4", headBytes = ebml, savedLength = -1L,
                streamEndedCleanly = true,
            ),
        )
    }

    @Test
    fun `the single path gate fails an unknown total whose saved length disagrees with the bytes written`() {
        val ebml = byteArrayOf(
            0x1A, 0x45, 0xDF.toByte(), 0xA3.toByte(),
            0x42, 0x82.toByte(), 0x84.toByte(), 0x01,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        )
        val failure = DownloadService.singlePathGateFailure(
            downloaded = 450_000_000L, total = 0L, contentType = "video/mp4",
            fileName = "Title [720p].mp4", headBytes = ebml, savedLength = 1_000L,
            streamEndedCleanly = true,
        )
        assertNotNull(failure)
        assertEquals(DeviceDownloadErrorKind.SAVE_FAILED, failure?.kind)
        assertEquals("Saved file is 1000 of 450000000 bytes.", failure?.message)
    }

    @Test
    fun `a download WITH a size still goes through the existing guards unchanged`() {
        // Partial: refused with the shortfall named.
        assertEquals(
            "Incomplete: 400 of 1000 bytes.",
            DownloadService.completionDefect(400, 1_000, "video/mp4"),
        )
        // Descriptor total still wins over the transport total.
        assertEquals(
            1_045_590_762L,
            DownloadService.effectiveDownloadTotal(1_045_590_762L, 27_500_000_000L),
        )
        // A transport total that disagrees with the descriptor still
        // means a different file.
        assertTrue(DownloadService.transportTotalMismatch(1_045_590_762L, 27_500_000_000L))
        // The single-path gate still fails a sized download whose saved
        // length disagrees with the total.
        val ebml = byteArrayOf(
            0x1A, 0x45, 0xDF.toByte(), 0xA3.toByte(),
            0x42, 0x82.toByte(), 0x84.toByte(), 0x01,
            0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        )
        val failure = DownloadService.singlePathGateFailure(
            downloaded = 1_045_590_762L, total = 1_045_590_762L, contentType = "video/mp4",
            fileName = "Title [720p].mp4", headBytes = ebml, savedLength = 1_000L,
        )
        assertNotNull(failure)
        assertEquals(DeviceDownloadErrorKind.SAVE_FAILED, failure?.kind)
    }
}
