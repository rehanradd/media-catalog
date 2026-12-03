package com.raddstream.app.player

import com.raddstream.app.network.models.Playability
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Session 155 (S2): a start failure must never retry the SAME rendition.
 *
 * The S2 log shows 22 presses of our redirector in 2.5 min and no frame:
 * each retry of the same unplayable file re-pays the redirector's 6-12 s
 * live resolve, so the 30 s start budget is spent re-resolving one copy
 * instead of trying a different one. Before the first frame, a failure
 * hops to a backup handle / the next rank at once. After the first frame
 * the policy's retry_same still applies — a mid-playback blip is worth
 * one same-file retry.
 */
class RenditionFailoverStartTest {

    private fun rung(
        rank: Int,
        handle: String,
        backups: List<String> = emptyList(),
        playability: Playability = Playability.STREAM,
        url: String? = "http://127.0.0.1:8080/api/v1/stream?id=$handle",
    ) = PlaybackRendition(
        rank = rank,
        releaseId = 7,
        print = PrintInfo(label = "Title"),
        playback = PlaybackInfo(
            playUrl = url,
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
    fun `a start failure hops to the backup at once, never retries the same rendition`() {
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1", "b-a2")),
            rung(2, "h-b"),
        )
        assertEquals(0, subject.selectInitial())

        val hop = subject.onFailure(
            "ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT ...",
            beforeFirstFrame = true,
        )
        hop as FailoverDecision.AdvanceBackup
        assertEquals(0, hop.index)
        assertEquals("b-a1", hop.streamId)
        assertEquals("http://127.0.0.1:8080/api/v1/stream?id=b-a1", hop.playUrl)
    }

    @Test
    fun `a start failure with no backup advances to the next rank at once`() {
        val subject = machine(rung(1, "h-a"), rung(2, "h-b"))
        assertEquals(0, subject.selectInitial())

        val advance = subject.onFailure(
            "ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT ...",
            beforeFirstFrame = true,
        )
        advance as FailoverDecision.Advance
        assertEquals(1, advance.index)
    }

    @Test
    fun `a start failure on the last rank hands off, never retries`() {
        val subject = machine(rung(1, "h-a"))
        assertEquals(0, subject.selectInitial())

        val decision = subject.onFailure(
            "ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT ...",
            beforeFirstFrame = true,
        )
        decision as FailoverDecision.Handoff
        assertEquals(HandoffWhy.NO_CANDIDATE_LEFT, decision.why)
    }

    @Test
    fun `a failure after the first frame still retries the same rendition`() {
        val subject = machine(rung(1, "h-a", backups = listOf("b-a1")), rung(2, "h-b"))
        assertEquals(0, subject.selectInitial())

        assertTrue(subject.onFailure("HTTP 403", beforeFirstFrame = false) is FailoverDecision.RetrySame)
    }

    /**
     * Session 158 (S5): a dead handle (404/403/410 from our own
     * redirector) never retries the SAME rendition — not even after the
     * first frame, where the policy's retry_same otherwise applies. The
     * S5 log shows the player pressing dead handles ~1/sec until the
     * server's per-minute bucket 429'd the session; a 404 means "no
     * playable source for that handle", and re-pressing the same address
     * can only re-pay the resolve. The dead handle hops to a backup /
     * the next rank at once, whenever it fails.
     */
    @Test
    fun `a dead handle after the first frame hops to the backup instead of retrying the same rendition`() {
        val subject = machine(rung(1, "h-a", backups = listOf("b-a1")), rung(2, "h-b"))
        assertEquals(0, subject.selectInitial())

        val hop = subject.onFailure("Response code: 404", beforeFirstFrame = false, isDeadHandle = true)
        hop as FailoverDecision.AdvanceBackup
        assertEquals("b-a1", hop.streamId)
    }

    @Test
    fun `a dead handle after the first frame with no backup advances to the next rank`() {
        val subject = machine(rung(1, "h-a"), rung(2, "h-b"))
        assertEquals(0, subject.selectInitial())

        val advance = subject.onFailure("Response code: 410", beforeFirstFrame = false, isDeadHandle = true)
        advance as FailoverDecision.Advance
        assertEquals(1, advance.index)
    }

    @Test
    fun `a dead handle on the last rank hands off, never retries`() {
        val subject = machine(rung(1, "h-a"))
        assertEquals(0, subject.selectInitial())

        val decision = subject.onFailure("Response code: 403", beforeFirstFrame = false, isDeadHandle = true)
        decision as FailoverDecision.Handoff
        assertEquals(HandoffWhy.NO_CANDIDATE_LEFT, decision.why)
    }

    @Test
    fun `a start failure consumes the same-rendition retry, so a later failure hops on`() {
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1", "b-a2")),
            rung(2, "h-b"),
        )
        assertEquals(0, subject.selectInitial())

        // Start failure: hops to b-a1 at once (no same-rendition retry).
        val first = subject.onFailure("timeout", beforeFirstFrame = true)
        assertTrue(first is FailoverDecision.AdvanceBackup)
        assertEquals("b-a1", (first as FailoverDecision.AdvanceBackup).streamId)

        // The backup then fails mid-playback: the same-rendition retry was
        // already spent by the start failure, so it hops to b-a2, not RetrySame.
        val second = subject.onFailure("timeout", beforeFirstFrame = false)
        assertTrue(second is FailoverDecision.AdvanceBackup)
        assertEquals("b-a2", (second as FailoverDecision.AdvanceBackup).streamId)
    }

    // ── Session 159 (S5): the failed attempt was the kept copy ─────────────
    //
    // handleLoad prefers a kept/partial file on disk over the live link, so
    // the first load may never touch the redirector at all (S5: the player
    // never received a 302 on its first load, while S4's identical title
    // did). A pre-frame failure of that copy must fall back to the live
    // link — RetrySame here reloads the bundle's own address, not the
    // failed copy — instead of handing off with "nothing playable" while
    // the live link was never tried.

    @Test
    fun `a pre-frame failure of a kept copy retries the live link instead of handing off`() {
        val subject = machine(rung(1, "h-a"))
        assertEquals(0, subject.selectInitial())

        val decision = subject.onFailure(
            "ERROR_CODE_IO_BAD_HTTP_STATUS Response code: 416",
            beforeFirstFrame = true,
            isLocalCopyAttempt = true,
        )
        decision as FailoverDecision.RetrySame
        assertEquals(0, decision.index)
        assertEquals("kept copy failed — trying the live link", decision.record.action)
    }

    @Test
    fun `the live-link fallback is spent after one use, a second pre-frame failure hands off`() {
        val subject = machine(rung(1, "h-a"))
        assertEquals(0, subject.selectInitial())

        val first = subject.onFailure(
            "ERROR_CODE_IO_BAD_HTTP_STATUS Response code: 416",
            beforeFirstFrame = true,
            isLocalCopyAttempt = true,
        )
        assertTrue(first is FailoverDecision.RetrySame)

        // The live link then fails before a frame too: the retry_same
        // budget is spent, so this hands off exactly as a live start
        // failure always did — no second bite at the same rung.
        val second = subject.onFailure(
            "ERROR_CODE_IO_NETWORK_CONNECTION_TIMEOUT ...",
            beforeFirstFrame = true,
        )
        second as FailoverDecision.Handoff
        assertEquals(HandoffWhy.NO_CANDIDATE_LEFT, second.why)
    }

    @Test
    fun `a local-copy failure prefers the live link over hopping to another handle`() {
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1")),
            rung(2, "h-b"),
        )
        assertEquals(0, subject.selectInitial())

        // The same handle's live URL is tried before any backup handle is
        // burned: same quality, same source, no downgrade.
        val decision = subject.onFailure(
            "ERROR_CODE_IO_BAD_HTTP_STATUS Response code: 416",
            beforeFirstFrame = true,
            isLocalCopyAttempt = true,
        )
        assertTrue(decision is FailoverDecision.RetrySame)
    }

    @Test
    fun `a mid-playback local failure still retries the same rendition`() {
        val subject = machine(rung(1, "h-a", backups = listOf("b-a1")), rung(2, "h-b"))
        assertEquals(0, subject.selectInitial())

        assertTrue(
            subject.onFailure("HTTP 403", beforeFirstFrame = false, isLocalCopyAttempt = true)
                is FailoverDecision.RetrySame,
        )
    }

    // ── Batch C (2026-11-14, 429-storm audit): a rate limit is a pause, not a hop ─
    //
    // The server's per-IP play bucket (30/min) is full: every hop or rank step
    // re-presses the same refused bucket — the Robo run showed 85×429 in 215
    // presses, the machine walking the whole ladder into 429s. So a 429 hands
    // off at once as RATE_LIMITED, before the first frame and after it, with
    // the retry budget untouched. The viewer waits a moment and retries by
    // hand from the give-up card; nothing re-presses on its own.

    @Test
    fun `a rate limit before the first frame hands off at once, never hops or advances`() {
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1", "b-a2")),
            rung(2, "h-b"),
        )
        assertEquals(0, subject.selectInitial())

        val decision = subject.onFailure(
            "Response code: 429",
            beforeFirstFrame = true,
            isRateLimited = true,
        )
        decision as FailoverDecision.Handoff
        assertEquals(HandoffWhy.RATE_LIMITED, decision.why)
        // One record, the pause itself: no backup was burned, no rank stepped.
        assertEquals(1, subject.log.size)
        assertTrue(subject.log.last().action.contains("rate limited"))
    }

    @Test
    fun `a rate limit after the first frame does not retry the same rendition`() {
        val subject = machine(rung(1, "h-a", backups = listOf("b-a1")), rung(2, "h-b"))
        assertEquals(0, subject.selectInitial())

        val decision = subject.onFailure(
            "Response code: 429",
            beforeFirstFrame = false,
            isRateLimited = true,
        )
        decision as FailoverDecision.Handoff
        assertEquals(HandoffWhy.RATE_LIMITED, decision.why)
    }

    @Test
    fun `a rate limit leaves the retry budget untouched for the next failure`() {
        val subject = machine(rung(1, "h-a"))
        assertEquals(0, subject.selectInitial())

        val limited = subject.onFailure("Response code: 429", isRateLimited = true)
        assertTrue(limited is FailoverDecision.Handoff)

        // The 429 consumed no attempt: the next ordinary failure still gets
        // its same-rendition retry, exactly as if the 429 never happened.
        val retry = subject.onFailure("HTTP 403", beforeFirstFrame = false)
        assertTrue(retry is FailoverDecision.RetrySame)
    }

    // ── 3 Dec 2026 (inventory 1-5): the retry storm ──────────────────────
    //
    // One dead link burned ~45 stream presses in ~90 s: the machine walked
    // the whole backup list at once (~1/sec) and the server's per-minute
    // bucket 429'd the session. A press now walks at most three runner-ups
    // per rung, and each hop waits — the wait doubling per hop — instead of
    // re-pressing at once.

    @Test
    fun `a rung stops after three runner-ups and steps down instead of walking the whole list`() {
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1", "b-a2", "b-a3", "b-a4", "b-a5")),
            rung(2, "h-b"),
        )
        assertEquals(0, subject.selectInitial())

        repeat(3) { i ->
            val hop = subject.onFailure(
                "Response code: 404", beforeFirstFrame = true, isDeadHandle = true,
            )
            hop as FailoverDecision.AdvanceBackup
            assertEquals("b-a${i + 1}", hop.streamId)
        }

        // The 4th and 5th runner-ups exist but are never walked: the press
        // steps down a rank instead of burning the rest of the rung.
        val advance = subject.onFailure(
            "Response code: 404", beforeFirstFrame = true, isDeadHandle = true,
        )
        advance as FailoverDecision.Advance
        assertEquals(1, advance.index)
    }

    @Test
    fun `each hop waits longer than the last, up to the cap`() {
        val subject = machine(
            rung(1, "h-a", backups = listOf("b-a1", "b-a2", "b-a3")),
            rung(2, "h-b", backups = listOf("b-b1", "b-b2")),
        )
        assertEquals(0, subject.selectInitial())

        fun fail(): FailoverDecision = subject.onFailure(
            "Response code: 404", beforeFirstFrame = true, isDeadHandle = true,
        )

        // Policy backoff is 500 ms: 500, 1000, 2000, 4000, then the 6.4 s cap
        // (500 * 16 = 8000, capped) — the wait doubles per hop, never past it.
        assertEquals(500L, (fail() as FailoverDecision.AdvanceBackup).backoffMs)
        assertEquals(1_000L, (fail() as FailoverDecision.AdvanceBackup).backoffMs)
        assertEquals(2_000L, (fail() as FailoverDecision.AdvanceBackup).backoffMs)
        assertEquals(4_000L, (fail() as FailoverDecision.Advance).backoffMs)
        assertEquals(6_400L, (fail() as FailoverDecision.AdvanceBackup).backoffMs)
        assertEquals(6_400L, (fail() as FailoverDecision.AdvanceBackup).backoffMs)
    }

    @Test
    fun `the backup cap defaults to three when the server sends no policy field`() {
        assertEquals(3, PlaybackFailurePolicy().maxBackupsPerRung)
        assertEquals(800L, PlaybackFailurePolicy().backoffMs)
    }
}
