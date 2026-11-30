package com.raddstream.app.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Session 120: the keep status used to read "Keeping 0 B of 3.05 GB" while a
 * start never landed, which reads as "the player is downloading the whole
 * file before it will play". Playback streams from the redirector at once;
 * the keep is a background copy. The status says so and never quotes the full
 * file size as a download still owed. (P1-16: the KeepChip row is gone — the
 * same text rides the scrubber/time row now.)
 */
class KeepStatusTextTest {

    @Test
    fun `a keeping status names the background copy, not a download owed`() {
        val text = CacheAffordance.chipText(KeepUiState.Keeping(0L, 3_050_000_000L, 0L))
        assertEquals("Saving a copy in the background", text)
        assertFalse("chip must not quote the file size as a pending download", text.contains("3.05"))
        assertFalse("chip must not show zero bytes saved as a stalled download", text.contains("0 B"))
    }

    @Test
    fun `a keeping status may still show the live save rate`() {
        val text = CacheAffordance.chipText(KeepUiState.Keeping(40_000_000L, 3_050_000_000L, 1_200_000L))
        assertEquals("Saving a copy in the background · 1.2 MB/s", text)
    }

    @Test
    fun `watching and stored chips keep their words`() {
        assertEquals(
            "40.0 MB of 3.05 GB saved",
            CacheAffordance.chipText(KeepUiState.Watching(40_000_000L, 3_050_000_000L, false, null)),
        )
        assertEquals("Kept ✓", CacheAffordance.chipText(KeepUiState.Stored(true, null)))
    }

    @Test
    fun `time row chip drops the sentence that cannot fit the 110dp slot`() {
        // Screenshot pass 2 (30 Nov 2026): the full chipText for a stored
        // app-private copy is "Kept ✓ · Playable in RADD Stream only"
        // (41 chars) and the live player truncated it to "Kept ✓ ·
        // Playable i…". The time row carries the status only; the lock
        // note lives in the keep sheet.
        assertEquals(
            "Kept ✓",
            CacheAffordance.timeRowChipText(
                KeepUiState.Stored(true, "Playable in RADD Stream only"),
            ),
        )
        assertEquals(
            "Saving a copy",
            CacheAffordance.timeRowChipText(KeepUiState.Keeping(40_000_000L, 3_050_000_000L, 1_200_000L)),
        )
        assertEquals(
            "40.0 MB saved",
            CacheAffordance.timeRowChipText(
                KeepUiState.Watching(40_000_000L, 3_050_000_000L, false, null),
            ),
        )
    }

    @Test
    fun `every time row chip fits the 110dp slot at 11sp`() {
        // ~20 characters is what the slot holds; the bound is the contract,
        // the three cases above are the shapes. A GB-scale save is the
        // longest watching form.
        val texts = listOf(
            CacheAffordance.timeRowChipText(KeepUiState.Stored(true, "Playable in RADD Stream only")),
            CacheAffordance.timeRowChipText(KeepUiState.Keeping(40_000_000L, 3_050_000_000L, 1_200_000L)),
            CacheAffordance.timeRowChipText(KeepUiState.Watching(3_050_000_000L, 3_050_000_000L, false, null)),
            CacheAffordance.timeRowChipText(KeepUiState.Watching(40_000_000L, null, false, null)),
        )
        for (text in texts) {
            assertTrue("time-row chip must fit the slot: \"$text\"", text.length <= 20)
        }
    }
}
