package com.raddstream.app.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** App-design audit (2026-11-12, issue #4): one status word per state. */
class PlayerStatusWordTest {

    @Test
    fun startInFlightIsLoadingEvenWhenPaused() {
        assertEquals(
            PlayerStatusWord.LOADING,
            playerStatusWord(StartPhase.STARTING, isBuffering = false, isPlaying = false),
        )
    }

    @Test
    fun midPlayStallIsBuffering() {
        assertEquals(
            PlayerStatusWord.BUFFERING,
            playerStatusWord(StartPhase.NONE, isBuffering = true, isPlaying = true),
        )
    }

    @Test
    fun settledPauseIsPaused() {
        assertEquals(
            PlayerStatusWord.PAUSED,
            playerStatusWord(StartPhase.NONE, isBuffering = false, isPlaying = false),
        )
    }

    @Test
    fun playingIsNoWord() {
        assertEquals(
            PlayerStatusWord.NONE,
            playerStatusWord(StartPhase.NONE, isBuffering = false, isPlaying = true),
        )
    }

    // Video-audit #3 (27 Nov 2026): the live mark flicked LIVE ↔ PAUSED
    // every ~2 s on the Madani rebuffer cycle, because ExoPlayer reports
    // isPlaying false while its state is BUFFERING. A stall keeps LIVE;
    // only a settled pause reads PAUSED.

    @Test
    fun aBufferingLivePictureKeepsTheLiveMark() {
        assertFalse(liveMarkPaused(isPlaying = false, isBuffering = true, startPhase = StartPhase.NONE))
        assertFalse(liveMarkPaused(isPlaying = true, isBuffering = true, startPhase = StartPhase.NONE))
    }

    @Test
    fun aSettledLivePauseReadsPaused() {
        assertTrue(liveMarkPaused(isPlaying = false, isBuffering = false, startPhase = StartPhase.NONE))
    }

    @Test
    fun aStartingLivePictureDoesNotReadPaused() {
        assertFalse(liveMarkPaused(isPlaying = false, isBuffering = false, startPhase = StartPhase.STARTING))
        assertFalse(liveMarkPaused(isPlaying = false, isBuffering = true, startPhase = StartPhase.STARTING))
    }

    // F4 (Batch B): the buffering notice's percent.

    @Test
    fun bufferingPercentIsHalfWhenHalfTheFileIsBuffered() {
        assertEquals(50, bufferingPercent(bufferedMs = 45_000, durationMs = 90_000))
    }

    @Test
    fun bufferingPercentIsNullBeforeADurationIsKnown() {
        assertNull(bufferingPercent(bufferedMs = 1_000, durationMs = 0))
    }

    @Test
    fun bufferingPercentIsNullOnALiveStream() {
        // A live window's "percent" is a DVR-window fraction, not progress.
        assertNull(bufferingPercent(bufferedMs = 60_000, durationMs = 7_200_000, isLive = true))
    }

    @Test
    fun bufferingPercentClampsPastTheEndToOneHundred() {
        assertEquals(100, bufferingPercent(bufferedMs = 95_000, durationMs = 90_000))
    }

    // F29 (Batch B): a live stream has no seek path at all.

    @Test
    fun aLiveStreamCannotSeekEvenUnlocked() {
        assertFalse(PlayerUiState(isLive = true, durationMs = 7_200_000).seekEnabled)
    }

    @Test
    fun aLockedVodCannotSeekEither() {
        assertFalse(PlayerUiState(locked = true, durationMs = 90_000).seekEnabled)
    }

    @Test
    fun anUnlockedVodCanSeek() {
        assertTrue(PlayerUiState(durationMs = 90_000).seekEnabled)
    }

    // PL-13 (7 Dec 2026): Media3's own seekability is the third leg —
    // a tail-cued MKV reports unseekable (FLAG_DISABLE_SEEK_FOR_CUES)
    // and every seek on it is a silent no-op, so the surfaces dim.

    @Test
    fun anUnseekableVodCannotSeekEvenUnlocked() {
        assertFalse(PlayerUiState(durationMs = 90_000, mediaSeekable = false).seekEnabled)
    }

    @Test
    fun aLiveStreamCannotSeekEvenWhenMedia3CallsItSeekable() {
        assertFalse(PlayerUiState(isLive = true, durationMs = 7_200_000, mediaSeekable = true).seekEnabled)
    }

    @Test
    fun aSeekableVodCanSeek() {
        assertTrue(PlayerUiState(durationMs = 90_000, mediaSeekable = true).seekEnabled)
    }
}
