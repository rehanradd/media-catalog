package com.raddstream.app.player

import androidx.media3.common.Player

/**
 * The four moments of a start attempt, in the order a viewer meets them.
 *
 * A start that lands in under two seconds needs no narration at all — the picture is the
 * narration. Past two seconds the viewer deserves to know the wait is normal; past eight
 * they deserve something to press; past sixty the attempt itself is the problem, and the
 * player stops pretending otherwise.
 */
enum class StartDeadlineStage {
    /** Under two seconds, or a frame already on screen: say nothing. */
    SILENT,

    /** Two to eight seconds: one extra line, no panic. */
    HINT,

    /** Eight to sixty seconds: Retry and Try another print. */
    ACTIONS,

    /** Sixty seconds with no frame: stop trying, hand the viewer the choice. */
    GIVE_UP,
}

/**
 * The start budget (research rule 4.1), as a pure policy: elapsed milliseconds since the
 * load was requested, and whether a first frame has rendered. No clock, no thread, no
 * player — the ViewModel feeds it the elapsed time its ticker already measures, and the
 * screen reads the stage off [PlayerUiState.startDeadlineStage].
 *
 * The numbers are the measured resolve ceiling, not the plan's
 * defaults (D5: 30 s). Screenshot pass 3 (30 Nov 2026): a cold
 * /api/v1/stream resolve took 47.16 s live (One Piece S1E1, release
 * 3545588 — Google usercontent URL; the file itself is fine, Range 200
 * in 2.63 s), and the same call minutes later took 0.01 s — a
 * resolved_cache hit, so Session 153's "a repeat press costs the same
 * again" is stale. The 20 s watchdog failed the attempt over and the
 * 30 s card gave up, both below the measured ceiling, so a playable link
 * read as "Nothing playable". Give-up is 60 s now, the watchdog 50 s.
 * A first frame disarms the deadline at any age — a start that lands
 * late is a start, not a failure.
 */
object StartDeadline {

    /** The soft hint appears here: two seconds, the research abandonment knee. */
    const val HINT_AFTER_MS = 2_000L

    /** The actions appear here: eight seconds, long enough that Retry is honest. */
    const val ACTIONS_AFTER_MS = 8_000L

    /** The hard give-up: sixty seconds with no frame. */
    const val GIVE_UP_AFTER_MS = 60_000L

    /**
     * The service-side stall watchdog (2026-11-12 rework, raised 2026-11-13, raised again
     * to 50 s in screenshot pass 3, 30 Nov 2026 — see below): fifty seconds with no first
     * frame and the player fails the attempt over to the next candidate on its own — the
     * same moment the screen starts offering Retry / Try another print. A load that errors
     * fails over at once through the player-error path; a load that never errors and never
     * renders — a hung resolve, a stalled CDN, a playlist that never arrives — used to sit
     * on the "Warming the link" notice until the sixty-second card, and nothing ever
     * advanced it.
     *
     * Screenshot pass 3 (30 Nov 2026): fifty, not twenty. A cold
     * /api/v1/stream resolve took 47.16 s live (One Piece S1E1), so the
     * twenty-second watchdog fired on a load that would have played —
     * the frame lands a couple of seconds after the 302, inside the
     * fifty-second budget. A truly hung resolve (the 180 s stall) still
     * fails over well before the sixty-second card. Must stay below
     * [GIVE_UP_AFTER_MS]: the watchdog is the automatic failover, the
     * sixty-second card is the last resort.
     */
    const val START_WATCHDOG_MS = 50_000L

    /**
     * The per-rung stall budget (3 Dec 2026, Doraemon 2626 re-test): ten
     * seconds with no first frame and not a byte buffered, and Auto
     * abandons the rung for the next one instead of burning the whole
     * fifty-second watchdog on a single stalled address. Ten seconds is
     * past the eight-second ACTIONS stage — the screen is already offering
     * Retry by then — and past a fresh-cache resolve (2–3 s) and an aging
     * re-probe (5 s cap), so a healthy-but-slow load is not killed. A
     * load that HAS buffered anything is progressing, not stalled, and
     * keeps the full fifty seconds (see [shouldAbandonRung]).
     *
     * The budget is per rung, not per attempt: three stalled rungs cost
     * at most thirty seconds, still inside the sixty-second give-up.
     * Must stay below [START_WATCHDOG_MS].
     */
    const val PER_RUNG_STALL_MS = 10_000L

    /**
     * True when a rung has produced nothing worth waiting on: no first
     * frame and not a byte buffered after [PER_RUNG_STALL_MS]. Pure, so a
     * unit test pins the timeout with fake elapsed times, not a
     * wall-clock sleep — the service feeds it the player's own
     * `totalBufferedDuration` when its stall timer fires.
     */
    fun shouldAbandonRung(elapsedMs: Long, hasFirstFrame: Boolean, bufferedMs: Long): Boolean =
        !hasFirstFrame && elapsedMs >= PER_RUNG_STALL_MS && bufferedMs <= 0L

    fun stage(elapsedMs: Long, firstFrame: Boolean): StartDeadlineStage = when {
        firstFrame -> StartDeadlineStage.SILENT
        elapsedMs < HINT_AFTER_MS -> StartDeadlineStage.SILENT
        elapsedMs < ACTIONS_AFTER_MS -> StartDeadlineStage.HINT
        elapsedMs < GIVE_UP_AFTER_MS -> StartDeadlineStage.ACTIONS
        else -> StartDeadlineStage.GIVE_UP
    }

    /**
     * What counts as a first frame, from the player's own state — READY only.
     * A known duration is NOT a frame: ExoPlayer learns the duration from the
     * playlist or the file header while the picture is still black, so a
     * stalled copy can sit at a known duration for minutes and never render.
     * The ticker used to disarm the deadline on `isPlaying || duration > 0`,
     * which is how a dead copy buffered forever with no error (Pushpa 2, APK
     * 270 retest: the playlist loaded, the duration was known, the screen
     * stayed black with the spinner until the session expired). READY means
     * the pipeline can render; a paused player still reaches READY, so
     * pausing before the first frame does not trip the deadline either.
     */
    fun hasFirstFrame(playbackState: Int): Boolean =
        playbackState == Player.STATE_READY

    /**
     * The start notice's elapsed line — whole seconds, shown only once the wait has
     * passed ten seconds, so a normal 2–3 s start never grows a counter. "Trying HD
     * 720p · 12s" with a rung, "12s" without one; null below the threshold, and the
     * card hides the line then. Counts from the request (Play press), not from the
     * URL — the resolve wait is the wait, and the stage clock starts only once
     * Media3 holds a URL.
     */
    fun formatWaitElapsed(rungLabel: String?, elapsedMs: Long): String? {
        val seconds = elapsedMs / 1_000L
        if (seconds < 10L) return null
        return if (rungLabel.isNullOrBlank()) "${seconds}s"
        else "Trying $rungLabel · ${seconds}s"
    }

    /**
     * The print sheet's proof of the budget — "1.4 s", one decimal, never negative. The
     * owner reads the real start off his own phone from this line.
     */
    fun formatSeconds(elapsedMs: Long): String =
        "%.1f s".format((elapsedMs / 1_000.0).coerceAtLeast(0.0))
}
