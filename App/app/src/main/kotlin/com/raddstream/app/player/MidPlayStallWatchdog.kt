package com.raddstream.app.player

/**
 * The mid-play stall watchdog (9 Dec 2026, AirFlix §3 parity): after the
 * first frame has landed, thirty seconds with no playback progress — the
 * playhead does not advance — and the source is abandoned for the next
 * one, exactly as a player error would abandon it. AirFlix runs the same
 * rule (`SOURCE_STALL_TIMEOUT_MS = 30_000`, a 250 ms ticker that fails the
 * source with "No playback progress for 30 seconds"); ours watched only
 * the start until now — [StartDeadline.START_WATCHDOG_MS] (50 s, no first
 * frame) and [StartDeadline.PER_RUNG_STALL_MS] (10 s, no first frame, nothing
 * buffered) — and both are disarmed by the first frame, so a copy that
 * renders one frame and then never moves sat on the buffering spinner
 * forever, with no error and no failover. A stall that never ends never
 * closed, so the [StallStepDown] counter never counted it either.
 *
 * Pure, like [StallStepDown]: the clock is the caller's
 * ([SystemClock.elapsedRealtime] in the service), passed in as [nowMs], so
 * a JVM test can run the whole thirty seconds without waiting for it.
 * The service owns the gates the policy cannot see — first frame seen,
 * playing/buffering (not paused), not casting, no hop pending — and feeds
 * this class only the playhead and the seek events.
 *
 * WHY POSITION ONLY: the playhead not advancing is the symptom the viewer
 * sees, and it is the whole rule AirFlix runs. Buffered bytes growing
 * while the playhead sits still is a copy the player cannot render, not
 * progress — it still fails over.
 *
 * WHY THE CAP: a ladder of stalled copies must not hop forever. Three
 * consecutive watchdog failovers with no progress between them — no
 * position advance at all — and the session hands off as
 * [HandoffWhy.STALLED] with a plain message, instead of a fourth hop.
 * Any real progress breaks the chain: [noteProgress] clears the count the
 * moment the playhead moves again, so a copy that plays for ten minutes
 * and then stalls starts a fresh count, not a spent one.
 */
class MidPlayStallWatchdog(
    private val stallTimeoutMs: Long = STALL_TIMEOUT_MS,
    private val maxWatchdogFailovers: Int = MAX_WATCHDOG_FAILOVERS,
    private val seekGraceMs: Long = SEEK_GRACE_MS,
) {

    init {
        require(stallTimeoutMs > 0L) { "stallTimeoutMs must be > 0" }
        require(maxWatchdogFailovers >= 1) { "maxWatchdogFailovers must be >= 1" }
        require(seekGraceMs >= 0L) { "seekGraceMs must be >= 0" }
    }

    private var lastPositionMs: Long = -1L
    private var lastProgressAtMs: Long = -1L
    private var lastSeekAtMs: Long = -1L
    private var consecutiveFailovers: Int = 0

    /**
     * The playhead, as the service's tick sees it. A move — either
     * direction; a seek landing and a loop both move it — restarts the
     * stall clock and clears the consecutive-failover count: playback
     * recovered, so an earlier stall is not part of this chain. The first
     * sighting only starts the clock; it is not a move.
     */
    fun noteProgress(positionMs: Long, nowMs: Long) {
        if (lastPositionMs < 0L) {
            lastPositionMs = positionMs
            lastProgressAtMs = nowMs
            return
        }
        if (positionMs != lastPositionMs) {
            lastPositionMs = positionMs
            lastProgressAtMs = nowMs
            consecutiveFailovers = 0
        }
    }

    /** A seek was requested: the playhead is about to jump, which is not a stall. */
    fun noteSeek(nowMs: Long) {
        lastSeekAtMs = nowMs
    }

    /**
     * True when the playhead has not moved for the whole timeout, and no
     * seek is in flight. False before the first sighting — nothing has
     * been watched yet — and inside the seek grace, so a seek that has
     * not landed yet never trips the watchdog.
     */
    fun isStalled(nowMs: Long): Boolean {
        if (lastProgressAtMs < 0L) return false
        if (lastSeekAtMs >= 0L && nowMs - lastSeekAtMs < seekGraceMs) return false
        return nowMs - lastProgressAtMs >= stallTimeoutMs
    }

    /**
     * A watchdog failover just fired. Returns true when the cap still
     * allows it — the first [MAX_WATCHDOG_FAILOVERS] consecutive
     * failovers — and false when the cap is reached and the session must
     * hand off instead of hopping again.
     */
    fun noteWatchdogFailover(): Boolean {
        consecutiveFailovers += 1
        return consecutiveFailovers <= maxWatchdogFailovers
    }

    /** How many consecutive watchdog failovers have fired without progress. */
    fun consecutiveFailoverCount(): Int = consecutiveFailovers

    /**
     * A new load: the stall clock restarts from the load's first sighting,
     * but the consecutive count survives — a hop onto a copy that stalls
     * at once is the same chain, not a fresh session.
     */
    fun resetProgress() {
        lastPositionMs = -1L
        lastProgressAtMs = -1L
        lastSeekAtMs = -1L
    }

    /** A new title: the clock and the consecutive count both start over. */
    fun resetSession() {
        resetProgress()
        consecutiveFailovers = 0
    }

    companion object {
        /** No playhead advance for this long, while playing/buffering, is a stall. */
        const val STALL_TIMEOUT_MS = 30_000L

        /** Consecutive watchdog failovers per play session before the handoff. */
        const val MAX_WATCHDOG_FAILOVERS = 3

        /** A seek in flight suppresses the watchdog for this long after it starts. */
        const val SEEK_GRACE_MS = 5_000L
    }
}
