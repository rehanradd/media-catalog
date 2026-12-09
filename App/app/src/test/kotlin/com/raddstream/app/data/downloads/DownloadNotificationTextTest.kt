package com.raddstream.app.data.downloads

import java.io.IOException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Phase 4 (Downloads #5/#6): the foreground notification carries the same
 * percent + bytes + speed + ETA as the row — never percent alone — and a
 * download failure maps to its stable kind, never a raw HTTP code.
 * Pure functions, so no Robolectric runner is needed.
 */
class DownloadNotificationTextTest {

    @Test
    fun downloadingTextReadsPercentBytesSpeedEta() {
        assertEquals(
            "Downloading 45% · 450 MB / 1.0 GB · 12.0 MB/s · about 1 min left",
            DownloadService.downloadNotificationText(450_000_000L, 1_000_000_000L, 12_000_000L, 60L),
        )
    }

    @Test
    fun downloadingTextReadsBytesWhileCalculating() {
        assertEquals(
            "Downloading 45% · 450 MB / 1.0 GB · calculating…",
            DownloadService.downloadNotificationText(450_000_000L, 1_000_000_000L, 0L, null),
        )
    }

    @Test
    fun downloadingTextBeforeTheFirstByteIsJustStarting() {
        assertEquals(
            "Downloading — starting…",
            DownloadService.downloadNotificationText(0L, 0L, 0L, null),
        )
    }

    @Test
    fun downloadingTextWithUnknownTotalShowsBytesAlone() {
        assertEquals(
            "Downloading 450 MB · calculating…",
            DownloadService.downloadNotificationText(450_000_000L, 0L, 0L, null),
        )
    }

    @Test
    fun httpFailuresMapToStableKinds() {
        assertEquals(
            DeviceDownloadErrorKind.LINK_EXPIRED,
            DownloadService.downloadFailureKind(DownloadHttpException(404)),
        )
        assertEquals(
            DeviceDownloadErrorKind.LINK_EXPIRED,
            DownloadService.downloadFailureKind(DownloadHttpException(410)),
        )
        assertEquals(
            DeviceDownloadErrorKind.HOST_REFUSED,
            DownloadService.downloadFailureKind(DownloadHttpException(403)),
        )
        assertEquals(
            DeviceDownloadErrorKind.RATE_LIMITED,
            DownloadService.downloadFailureKind(DownloadHttpException(429)),
        )
        assertEquals(
            DeviceDownloadErrorKind.TRANSFER_FAILED,
            DownloadService.downloadFailureKind(DownloadHttpException(500)),
        )
    }

    @Test
    fun nonHttpFailuresAreTransferFailures() {
        assertEquals(
            DeviceDownloadErrorKind.TRANSFER_FAILED,
            DownloadService.downloadFailureKind(IOException("socket closed")),
        )
    }

    // DL-1 (7 Dec 2026): a full disk mid-write is a failed save, never a
    // transfer failure — the row must read "Could not save the file on
    // this device", not "The connection dropped".

    @Test
    fun noSpaceLeftMapsToSaveFailed() {
        assertEquals(
            DeviceDownloadErrorKind.SAVE_FAILED,
            DownloadService.downloadFailureKind(IOException("No space left on device")),
        )
    }

    @Test
    fun noSpaceLeftWrappedInAnotherIOExceptionStillMapsToSaveFailed() {
        assertEquals(
            DeviceDownloadErrorKind.SAVE_FAILED,
            DownloadService.downloadFailureKind(
                IOException("write failed", IOException("No space left on device")),
            ),
        )
    }

    @Test
    fun noSpaceLeftCheckIsCaseInsensitive() {
        assertEquals(
            DeviceDownloadErrorKind.SAVE_FAILED,
            DownloadService.downloadFailureKind(IOException("NO SPACE LEFT ON DEVICE")),
        )
        assertEquals(
            DeviceDownloadErrorKind.TRANSFER_FAILED,
            DownloadService.downloadFailureKind(IOException("no space in the buffer")),
        )
    }

    @Test
    fun httpFailureWrappedAroundNoSpaceIsStillASaveFailure() {
        // ENOSPC wins over the HTTP code: the disk, not the server, is why
        // this download died.
        assertEquals(
            DeviceDownloadErrorKind.SAVE_FAILED,
            DownloadService.downloadFailureKind(
                DownloadHttpException(500).apply { initCause(IOException("No space left on device")) },
            ),
        )
    }

    // 9 Dec 2026 (re-mint, G2): which failures may be an expired mint worth
    // one re-resolve of the same handle — and which must never re-press.

    @Test
    fun expiredMintStatusesAreReMintable() {
        assertTrue(DownloadService.isReMintableFailure(DownloadHttpException(403)))
        assertTrue(DownloadService.isReMintableFailure(DownloadHttpException(404)))
        assertTrue(DownloadService.isReMintableFailure(DownloadHttpException(410)))
    }

    @Test
    fun midBodyDropIsReMintable() {
        assertTrue(DownloadService.isReMintableFailure(IOException("socket closed")))
        assertTrue(DownloadService.isReMintableFailure(IOException("read timed out")))
    }

    @Test
    fun rateLimitAndServerErrorsAreNotReMintable() {
        assertFalse(DownloadService.isReMintableFailure(DownloadHttpException(429)))
        assertFalse(DownloadService.isReMintableFailure(DownloadHttpException(500)))
        assertFalse(DownloadService.isReMintableFailure(DownloadHttpException(502)))
    }

    @Test
    fun aFullDiskIsNotReMintable() {
        assertFalse(DownloadService.isReMintableFailure(IOException("No space left on device")))
    }

    @Test
    fun nonIoFailuresAreNotReMintable() {
        assertFalse(DownloadService.isReMintableFailure(IllegalStateException("bug")))
    }
}
