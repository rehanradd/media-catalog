package com.raddstream.app.data.downloads

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * DL-1 (7 Dec 2026): the device-download fit check — the up-front refusal
 * at enqueue, mirroring Detail's free-space rule. A download that cannot
 * fit is refused in plain words before any byte moves, instead of dying
 * halfway and reading as a network drop. Pure function, so no Robolectric
 * runner is needed.
 */
class DeviceDownloadSpaceTest {

    private val gb = 1_000_000_000L
    private val floor = DEVICE_DOWNLOAD_SPACE_FLOOR_BYTES

    @Test
    fun aFileThatFitsWithTheFloorToSpareIsAdmitted() {
        assertEquals(
            DeviceFileSpaceVerdict.Ok,
            deviceFileFreeSpaceVerdict(freeBytes = 10 * gb, sizeBytes = 1 * gb),
        )
    }

    @Test
    fun aFileThatFitsOnlyWithoutTheFloorIsRefused() {
        // 1.4 GB free, 1 GB file: the file fits, the file + 500 MB floor
        // does not — the floor is the point, so this refuses.
        val verdict = deviceFileFreeSpaceVerdict(freeBytes = 1_400_000_000L, sizeBytes = 1 * gb)
        assertTrue(verdict is DeviceFileSpaceVerdict.NotEnough)
        assertEquals(1 * gb, (verdict as DeviceFileSpaceVerdict.NotEnough).neededBytes)
        assertEquals(1_400_000_000L, verdict.freeBytes)
    }

    @Test
    fun anUnknownSizeOnlyNeedsTheFloor() {
        assertEquals(
            DeviceFileSpaceVerdict.Ok,
            deviceFileFreeSpaceVerdict(freeBytes = 600_000_000L, sizeBytes = null),
        )
        val verdict = deviceFileFreeSpaceVerdict(freeBytes = 400_000_000L, sizeBytes = 0L)
        assertTrue(verdict is DeviceFileSpaceVerdict.NotEnough)
        // The message names the floor, never a zero size.
        assertEquals(floor, (verdict as DeviceFileSpaceVerdict.NotEnough).neededBytes)
        assertEquals(400_000_000L, verdict.freeBytes)
    }

    @Test
    fun exactlyEnoughRoomIsEnough() {
        assertEquals(
            DeviceFileSpaceVerdict.Ok,
            deviceFileFreeSpaceVerdict(freeBytes = 1 * gb + floor, sizeBytes = 1 * gb),
        )
    }

    @Test
    fun theFloorIsFiveHundredMegabytes() {
        // 500 MiB — the same value Detail's DOWNLOAD_SPACE_FLOOR_BYTES
        // uses (TwoButtonDetail.kt); one rule, two doors.
        assertEquals(500L * 1024L * 1024L, floor)
    }
}
