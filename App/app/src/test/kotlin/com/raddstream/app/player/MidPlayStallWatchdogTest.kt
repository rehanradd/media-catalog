package com.raddstream.app.player

import com.raddstream.app.network.models.Playability
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Mid-play stall watchdog (9 Dec 2026, AirFlix §3 parity): after the
 * first frame, thirty seconds with no playhead advance fails the source
 * over to the next one, at the preserved position — and three consecutive
 * watchdog failovers with no progress between them hand off instead of
 * hopping forever. The service owns the gates this class cannot see
 * (first frame seen, not paused, not casting, no hop pending); these
 * tests pin the pure policy: the clock, the seek grace, and the cap.
 */
class MidPlayStallWatchdogTest {

    @Test
    fun `thirty seconds with no progress is a stall`() {
        val subject = MidPlayStallWatchdog()
        subject.noteProgress(12_000L, 0L)
        assertFalse(subject.isStalled(29_999L))
        assertTrue(subject.isStalled(30_000L))
        assertTrue(subject.isStalled(60_000L))
    }

    @Test
    fun `no sighting yet is never a stall`() {
        val subject = MidPlayStallWatchdog()
        assertFalse(subject.isStalled(1_000_000L))
    }

    @Test
    fun `any playhead advance restarts the clock`() {
        val subject = MidPlayStallWatchdog()
        subject.noteProgress(12_000L, 0L)
        assertFalse(subject.isStalled(20_000L))
        subject.noteProgress(13_000L, 20_000L)
        assertFalse(subject.isStalled(49_999L))
        assertTrue(subject.isStalled(50_000L))
    }

    @Test
    fun `a seek in flight suppresses the watchdog for the grace`() {
        val subject = MidPlayStallWatchdog()
        subject.noteProgress(12_000L, 0L)
        // Thirty seconds frozen, but a seek started a second ago: the
        // playhead is about to jump, which is not a stall.
        subject.noteSeek(29_000L)
        assertFalse(subject.isStalled(30_000L))
        assertFalse(subject.isStalled(33_999L))
        // Past the five-second grace with still no move: a stall again.
        assertTrue(subject.isStalled(34_000L))
    }

    @Test
    fun `a seek landing restarts the clock through progress`() {
        val subject = MidPlayStallWatchdog()
        subject.noteProgress(12_000L, 0L)
        subject.noteSeek(29_000L)
        subject.noteProgress(300_000L, 29_500L)
        assertFalse(subject.isStalled(59_499L))
        assertTrue(subject.isStalled(59_500L))
    }

    @Test
    fun `three consecutive watchdog failovers are allowed, the fourth is not`() {
        val subject = MidPlayStallWatchdog()
        assertTrue(subject.noteWatchdogFailover())
        assertTrue(subject.noteWatchdogFailover())
        assertTrue(subject.noteWatchdogFailover())
        assertFalse(subject.noteWatchdogFailover())
        assertEquals(4, subject.consecutiveFailoverCount())
    }

    @Test
    fun `any progress after a failover breaks the chain`() {
        val subject = MidPlayStallWatchdog()
        subject.noteProgress(12_000L, 0L)
        assertTrue(subject.noteWatchdogFailover())
        assertTrue(subject.noteWatchdogFailover())
        // Playback recovered and the playhead moved: a fresh chain.
        subject.noteProgress(13_000L, 31_000L)
        assertEquals(0, subject.consecutiveFailoverCount())
        assertTrue(subject.noteWatchdogFailover())
        assertTrue(subject.noteWatchdogFailover())
        assertTrue(subject.noteWatchdogFailover())
        assertFalse(subject.noteWatchdogFailover())
    }

    @Test
    fun `a new load restarts the clock but keeps the chain`() {
        val subject = MidPlayStallWatchdog()
        subject.noteProgress(12_000L, 0L)
        assertTrue(subject.noteWatchdogFailover())
        assertTrue(subject.noteWatchdogFailover())
        // A hop onto a copy that stalls at once is the same chain, not a
        // fresh session — the clock restarts, the count survives.
        subject.resetProgress()
        assertFalse(subject.isStalled(1_000_000L))
        subject.noteProgress(12_000L, 40_000L)
        assertTrue(subject.isStalled(70_000L))
        assertTrue(subject.noteWatchdogFailover())
        assertFalse(subject.noteWatchdogFailover())
    }

    @Test
    fun `a new title resets the clock and the chain`() {
        val subject = MidPlayStallWatchdog()
        subject.noteProgress(12_000L, 0L)
        assertTrue(subject.noteWatchdogFailover())
        assertTrue(subject.noteWatchdogFailover())
        assertTrue(subject.noteWatchdogFailover())
        assertFalse(subject.noteWatchdogFailover())
        subject.resetSession()
        assertFalse(subject.isStalled(1_000_000L))
        assertEquals(0, subject.consecutiveFailoverCount())
        assertTrue(subject.noteWatchdogFailover())
    }

    // ── the machine side: a stall hops, never retries the same address ──

    private fun rung(
        rank: Int,
        handle: String,
        backups: List<String> = emptyList(),
    ) = PlaybackRendition(
        rank = rank,
        releaseId = 7,
        print = PrintInfo(label = "Title"),
        playback = PlaybackInfo(
            playUrl = "http://127.0.0.1:8080/api/v1/stream?id=$handle",
            streamId = handle,
            label = "Fast direct",
            kind = "direct",
            playabilityWire = Playability.STREAM.wire,
            resumable = true,
            backupStreamIds = backups,
        ),
    )

    private fun machine(vararg renditions: PlaybackRendition) = FailoverStateMachine(
        renditions.toList(), PlaybackFailurePolicy(retrySame = 1, maxRanks = 3, backoffMs = 500),
    )

    @Test
    fun `a stall hops straight to the runner-up, skipping the same-address retry`() {
        // A stalled address will not heal by re-pressing it: the machine
        // must hop at once, exactly as it does for a dead handle — unlike
        // an ordinary mid-play error, which spends retry_same first.
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1")),
            rung(2, "h-b"),
        )
        assertEquals(0, subject.selectInitial())
        val hop = subject.onFailure("No playback progress for 30 seconds", isStall = true)
        hop as FailoverDecision.AdvanceBackup
        assertEquals("b-a1", hop.streamId)
    }

    @Test
    fun `a stall with no runner-up steps down a rank`() {
        val subject = machine(rung(1, "h-a"), rung(2, "h-b"))
        assertEquals(0, subject.selectInitial())
        val step = subject.onFailure("No playback progress for 30 seconds", isStall = true)
        step as FailoverDecision.Advance
        assertEquals(1, step.index)
    }

    @Test
    fun `a stall on the last copy hands off, never retries`() {
        val subject = machine(rung(1, "h-a"))
        assertEquals(0, subject.selectInitial())
        val decision = subject.onFailure("No playback progress for 30 seconds", isStall = true)
        decision as FailoverDecision.Handoff
        assertEquals(HandoffWhy.NO_CANDIDATE_LEFT, decision.why)
    }

    @Test
    fun `an ordinary mid-play error still retries the same address first`() {
        // The stall flag must not change the ordinary path: a mid-play
        // blip is worth one same-file retry, a stall is not.
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1")),
            rung(2, "h-b"),
        )
        assertEquals(0, subject.selectInitial())
        assertTrue(subject.onFailure("HTTP 504") is FailoverDecision.RetrySame)
    }

    @Test
    fun `a stalled kept copy still falls back to the live link`() {
        // The S5 exception survives the stall flag: a kept copy that
        // stalls retries "the same rendition", which loads the live
        // redirector URL the copy stood in for — not another hop.
        val subject = machine(rung(1, "h-a", backups = listOf("b-a1")))
        assertEquals(0, subject.selectInitial())
        val retry = subject.onFailure(
            "No playback progress for 30 seconds",
            isStall = true,
            isLocalCopyAttempt = true,
        )
        assertTrue(retry is FailoverDecision.RetrySame)
    }
}
