package com.raddstream.app.player

import com.raddstream.app.network.models.Playability
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 9 Dec 2026 (re-mint, G2): when a minted link expires mid-play or before
 * load, the player re-presses the SAME handle — the redirector mints a fresh
 * upstream URL per request — and resumes from the last position, instead of
 * handing off or hopping to a different rendition. The re-mints are capped
 * per rendition per play session, with doubling backoff, so a dead handle
 * cannot spin forever; past the cap the honest EXPIRED_LINK handoff survives.
 */
class ReMintFailoverTest {

    private fun rung(
        rank: Int,
        handle: String,
        backups: List<String> = emptyList(),
        playability: Playability = Playability.STREAM,
    ) = PlaybackRendition(
        rank = rank,
        releaseId = 7,
        print = PrintInfo(label = "Title"),
        playback = PlaybackInfo(
            playUrl = "http://127.0.0.1:8080/api/v1/stream?id=$handle",
            streamId = handle,
            label = "Fast direct",
            kind = "direct",
            playabilityWire = playability.wire,
            resumable = true,
            backupStreamIds = backups,
        ),
    )

    private fun machine(vararg renditions: PlaybackRendition) = FailoverStateMachine(
        renditions.toList(), PlaybackFailurePolicy(retrySame = 1, maxRanks = 3, backoffMs = 500),
    )

    @Test
    fun `an expiry re-mints the same rendition, not a backup or a rank`() {
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1")),
            rung(2, "h-b"),
        )
        assertEquals(0, subject.selectInitial())
        val decision = subject.onFailure("link expired before load", isExpiry = true)
        decision as FailoverDecision.ReMint
        assertEquals(0, decision.index)
    }

    @Test
    fun `re-mint backoff doubles per attempt and the cap hands off`() {
        val subject = machine(rung(1, "h-a"), rung(2, "h-b"))
        assertEquals(0, subject.selectInitial())
        val first = subject.onFailure("link expired before load", isExpiry = true)
            as FailoverDecision.ReMint
        assertEquals(500L, first.backoffMs)
        val second = subject.onFailure("link expired before load", isExpiry = true)
            as FailoverDecision.ReMint
        assertEquals(1_000L, second.backoffMs)
        val third = subject.onFailure("link expired before load", isExpiry = true)
            as FailoverDecision.ReMint
        assertEquals(2_000L, third.backoffMs)
        assertEquals(FailoverStateMachine.MAX_REMINT_ATTEMPTS, 3)
        val exhausted = subject.onFailure("link expired before load", isExpiry = true)
        exhausted as FailoverDecision.Handoff
        assertEquals(HandoffWhy.EXPIRED_LINK, exhausted.why)
    }

    @Test
    fun `the re-mint cap is per rendition, not per session`() {
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1")),
            rung(2, "h-b"),
        )
        assertEquals(0, subject.selectInitial())
        // Spend one of rung 1's re-mints, then walk it off the ladder the
        // ordinary way: a non-expiry failure retries once, hops to the
        // backup, then steps down to rung 2 — which still has its own
        // full re-mint cap, because the cap is counted per rendition.
        assertTrue(subject.onFailure("link expired before load", isExpiry = true) is FailoverDecision.ReMint)
        assertTrue(subject.onFailure("HTTP 500") is FailoverDecision.RetrySame)
        val hop = subject.onFailure("HTTP 500")
        hop as FailoverDecision.AdvanceBackup
        val step = subject.onFailure("HTTP 500")
        step as FailoverDecision.Advance
        assertEquals(1, step.index)
        val reMint = subject.onFailure("link expired before load", isExpiry = true)
        reMint as FailoverDecision.ReMint
        assertEquals(1, reMint.index)
    }

    @Test
    fun `a re-mint reports nothing to the server`() {
        val subject = machine(rung(1, "h-a"), rung(2, "h-b"))
        assertEquals(0, subject.selectInitial())
        val decision = subject.onFailure("link expired before load", isExpiry = true)
        assertTrue(decision is FailoverDecision.ReMint)
        assertNull(midPlaybackReportClass(decision, isDeadHandle = true))
        assertNull(midPlaybackReportClass(decision))
    }
}
