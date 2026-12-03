package com.raddstream.app.data.cache

import androidx.media3.exoplayer.offline.Download
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * R3 — the Media3 download state → keep state mapping, kept pure so it is
 * testable without a DownloadManager: a stopped download reads PAUSED (not
 * DOWNLOADING), a removed one reads NOT_STARTED so the drive re-adds it,
 * and only COMPLETED ever means the keep is playable offline.
 */
class HlsKeepDownloadStateTest {

    @Test
    fun `completed is completed`() {
        assertEquals(
            HlsKeepDownloadState.COMPLETED,
            HlsKeepDownloader.mapHlsKeepState(Download.STATE_COMPLETED, Download.STOP_REASON_NONE),
        )
    }

    @Test
    fun `failed is failed`() {
        assertEquals(
            HlsKeepDownloadState.FAILED,
            HlsKeepDownloader.mapHlsKeepState(Download.STATE_FAILED, Download.STOP_REASON_NONE),
        )
    }

    @Test
    fun `queued and restarting are queued`() {
        assertEquals(
            HlsKeepDownloadState.QUEUED,
            HlsKeepDownloader.mapHlsKeepState(Download.STATE_QUEUED, Download.STOP_REASON_NONE),
        )
        assertEquals(
            HlsKeepDownloadState.QUEUED,
            HlsKeepDownloader.mapHlsKeepState(Download.STATE_RESTARTING, Download.STOP_REASON_NONE),
        )
    }

    @Test
    fun `downloading without a stop reason is downloading`() {
        assertEquals(
            HlsKeepDownloadState.DOWNLOADING,
            HlsKeepDownloader.mapHlsKeepState(Download.STATE_DOWNLOADING, Download.STOP_REASON_NONE),
        )
    }

    @Test
    fun `downloading with a stop reason is paused, never downloading`() {
        assertEquals(
            HlsKeepDownloadState.PAUSED,
            HlsKeepDownloader.mapHlsKeepState(
                Download.STATE_DOWNLOADING,
                HlsKeepDownloader.STOP_REASON_USER_PAUSED,
            ),
        )
    }

    @Test
    fun `an unknown state never claims completion`() {
        assertEquals(
            HlsKeepDownloadState.NOT_STARTED,
            HlsKeepDownloader.mapHlsKeepState(999, Download.STOP_REASON_NONE),
        )
    }

    @Test
    fun `a stopped download reads not started, not downloading`() {
        assertEquals(
            HlsKeepDownloadState.NOT_STARTED,
            HlsKeepDownloader.mapHlsKeepState(Download.STATE_STOPPED, Download.STOP_REASON_NONE),
        )
    }

    // ── 3 Dec 2026 (inventory 1-20): the keep completion gate ───────────
    //
    // Media3 calling a download COMPLETED is not enough: a playlist pointer
    // that never landed any segments would read READY with a "1 KB" total
    // and play nothing. A keep is only playable when it is complete, holds
    // real media (more than a manifest), and has a manifest URL the player
    // can open — and, when the manifest declared a total, holds at least
    // that many bytes.

    @Test
    fun `a completed download with no nameable local file never claims ready`() {
        assertFalse(
            HlsKeepCompletionEvidence(
                isComplete = true,
                bytesDownloaded = 1_200_000_000L,
                contentLength = -1L,
                manifestUrl = null,
            ).isPlayable,
        )
        assertFalse(
            HlsKeepCompletionEvidence(
                isComplete = true,
                bytesDownloaded = 1_200_000_000L,
                contentLength = -1L,
                manifestUrl = "",
            ).isPlayable,
        )
    }

    @Test
    fun `a completed download with zero stored bytes never claims ready`() {
        assertFalse(
            HlsKeepCompletionEvidence(
                isComplete = true,
                bytesDownloaded = 0L,
                contentLength = -1L,
                manifestUrl = "https://example.test/api/v1/stream?id=abc",
            ).isPlayable,
        )
        // A playlist-sized store is the manifest alone, not the title.
        assertFalse(
            HlsKeepCompletionEvidence(
                isComplete = true,
                bytesDownloaded = 1_157L,
                contentLength = -1L,
                manifestUrl = "https://example.test/api/v1/stream?id=abc",
            ).isPlayable,
        )
    }

    @Test
    fun `a completed download with real bytes and a manifest is playable`() {
        assertTrue(
            HlsKeepCompletionEvidence(
                isComplete = true,
                bytesDownloaded = 1_200_000_000L,
                contentLength = -1L,
                manifestUrl = "https://example.test/api/v1/stream?id=abc",
            ).isPlayable,
        )
        // A declared total the store meets is consistent.
        assertTrue(
            HlsKeepCompletionEvidence(
                isComplete = true,
                bytesDownloaded = 1_045_590_762L,
                contentLength = 1_045_590_762L,
                manifestUrl = "https://example.test/api/v1/stream?id=abc",
            ).isPlayable,
        )
        // Fewer stored bytes than the manifest declared is not consistent.
        assertFalse(
            HlsKeepCompletionEvidence(
                isComplete = true,
                bytesDownloaded = 500_000_000L,
                contentLength = 1_045_590_762L,
                manifestUrl = "https://example.test/api/v1/stream?id=abc",
            ).isPlayable,
        )
    }

    @Test
    fun `a download that is not complete never claims ready`() {
        assertFalse(
            HlsKeepCompletionEvidence(
                isComplete = false,
                bytesDownloaded = 1_200_000_000L,
                contentLength = -1L,
                manifestUrl = "https://example.test/api/v1/stream?id=abc",
            ).isPlayable,
        )
    }

    // ── 3 Dec 2026 (inventory 1-21): completion must not regress ───────
    //
    // The serveUri fallback trusts the Room task row when the Media3 index
    // entry is gone, and it trusts the index when the row has not caught
    // up — so a completed download must stay COMPLETED whatever stop
    // reason is recorded. A pause applied after completion must not
    // regress the keep to PAUSED and strand a finished title.

    @Test
    fun `a completed download stays completed even with a stop reason set`() {
        assertEquals(
            HlsKeepDownloadState.COMPLETED,
            HlsKeepDownloader.mapHlsKeepState(
                Download.STATE_COMPLETED,
                HlsKeepDownloader.STOP_REASON_USER_PAUSED,
            ),
        )
        assertEquals(
            HlsKeepDownloadState.COMPLETED,
            HlsKeepDownloader.mapHlsKeepState(
                Download.STATE_COMPLETED,
                Download.STOP_REASON_NONE,
            ),
        )
    }
}
