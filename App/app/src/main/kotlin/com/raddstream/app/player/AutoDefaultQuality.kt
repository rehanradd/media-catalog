package com.raddstream.app.player

/**
 * Automatic default quality (8 Dec 2026, owner direction 01:32 PKT): the app
 * picks the starting rung by itself instead of always starting at 480p.
 *
 * The rule, in precedence order:
 *  1. the viewer's OWN choice always wins — a rung tapped in the player
 *     quality picker, or a default band saved in Settings, is used unchanged
 *     and this file is never consulted for it ([resolveStartBand] enforces
 *     that; this object only names the default Auto starts from);
 *  2. a slow link starts at 480p, whatever the device — a rung the network
 *     cannot feed is a stall the viewer sees before the first frame;
 *  3. a tablet starts at 1080p, a phone at 720p.
 *
 * The default is a START, not a decision: Auto stays on, so the switcher
 * may still climb once the network proves it can feed a higher rung, and
 * [StallStepDown] drops it when playback stalls. The 480p of the old flat
 * default survives as the slow-network arm (and as [DEFAULT_START_BAND],
 * the fallback when no device/network answer was computed) — the standing
 * playback default it replaces was "480p unless the viewer set their own
 * default", and the replacement keeps exactly that shape, with the flat
 * 480p swapped for the device/network-aware one.
 *
 * Everything here is pure Kotlin — no player, no network, no Android type —
 * so the whole policy is JVM-unit-testable. The Android reads (smallest
 * screen width, estimated downstream bandwidth) live in the callers
 * ([PlayerViewModel.armQualityChoices], [ConnectivityProbe]) and arrive
 * here as plain numbers.
 */
object AutoDefaultQuality {

    /** The rung a phone starts on with a healthy link. */
    const val PHONE_DEFAULT_BAND = "720p"

    /** The rung a tablet starts on with a healthy link. */
    const val TABLET_DEFAULT_BAND = "1080p"

    /** The rung any device starts on when the link is slow. */
    const val SLOW_NETWORK_DEFAULT_BAND = "480p"

    /**
     * The smallest-screen-width cutoff for "tablet": the standard Android
     * sw600dp bucket. A phone in landscape is still a phone — its smallest
     * width is what counts, not the width it happens to be showing now.
     */
    const val TABLET_MIN_SMALLEST_WIDTH_DP = 600

    /**
     * Estimated downstream bandwidth below which a link is "slow": 720p's
     * nominal bitrate (3 Mbps, [AdaptiveQualitySwitcher.BAND_720_BPS]). A
     * link under it cannot feed the phone default, so the start drops to
     * 480p instead of stalling there. Zero or negative means the platform
     * does not know — unknown is NOT slow, so a missing estimate never
     * penalises a link that might be fast.
     */
    const val SLOW_NETWORK_MAX_KBPS = 3_000L

    /** True when [smallestScreenWidthDp] puts the device in the tablet bucket. */
    fun isTablet(smallestScreenWidthDp: Int): Boolean =
        smallestScreenWidthDp >= TABLET_MIN_SMALLEST_WIDTH_DP

    /**
     * True when the platform's estimated downstream bandwidth in kbps says
     * the link cannot feed the phone default. Unknown (<= 0) is not slow.
     */
    fun isSlowNetwork(downstreamBandwidthKbps: Long): Boolean =
        downstreamBandwidthKbps > 0 && downstreamBandwidthKbps < SLOW_NETWORK_MAX_KBPS

    /** The start band for this device on this link, before the ladder is consulted. */
    fun autoDefaultBand(isTablet: Boolean, isSlowNetwork: Boolean): String = when {
        isSlowNetwork -> SLOW_NETWORK_DEFAULT_BAND
        isTablet -> TABLET_DEFAULT_BAND
        else -> PHONE_DEFAULT_BAND
    }

    /**
     * [targetBand] fitted to [rungBands]: the highest rung at or below the
     * target's nominal bitrate, so a ladder with no 1080p rung starts a
     * tablet at 720p rather than naming a rung that does not exist. When
     * the ladder offers nothing that cheap, the cheapest rung it does offer
     * — the only honest start left. Null when the ladder is empty.
     */
    fun clampToLadder(targetBand: String, rungBands: List<String>): String? {
        if (rungBands.isEmpty()) return null
        val target = AdaptiveQualitySwitcher.nominalBitrateFor(targetBand)
        return rungBands
            .filter { AdaptiveQualitySwitcher.nominalBitrateFor(it) <= target }
            .maxByOrNull { AdaptiveQualitySwitcher.nominalBitrateFor(it) }
            ?: rungBands.minByOrNull { AdaptiveQualitySwitcher.nominalBitrateFor(it) }
    }
}

/**
 * The stall step-down (8 Dec 2026): when playback stalls repeatedly at the
 * current rung, Auto drops one rung — 1080p to 720p, 720p to 480p — and never
 * climbs back up in the same session.
 *
 * WHY TWO STALLS, AND WHY A MINIMUM LENGTH: a single buffering episode is
 * a hiccup — a segment boundary, a CDN hiccup, a tunnel — and dropping
 * quality for it would punish the viewer for noise. Two stalls close
 * together are a pattern, and only a stall that actually lasted
 * ([MIN_STALL_MS]) counts: sub-second buffering is the player refilling,
 * not a network that cannot feed the rung. Stalls further apart than
 * [STALL_WINDOW_MS] are separate bad days, not a pattern, so the count
 * ages out.
 *
 * WHY THE CEILING LIVES WITH THE DIRECTOR, NOT HERE: this class only
 * counts stalls and says when a step is due. The director owns the rung
 * and the session, so it owns the ceiling the step installs
 * ([AutoQualityDirector.stallStepDownTarget]) — the switcher's climb is
 * capped there, which is what stops the yo-yo: stall, down, recover,
 * climb, stall again. A manual quality change or a new title resets the
 * count through [AutoQualityDirector.configure], and this class never
 * steps up — there is no path back to a higher rung in its API at all.
 *
 * The clock is the caller's ([SystemClock.elapsedRealtime] in the
 * service), passed in as [nowMs], so a JVM test can run the whole window
 * without waiting for it.
 */
class StallStepDown(
    private val minStallMs: Long = MIN_STALL_MS,
    private val stallsToStepDown: Int = STALLS_TO_STEP_DOWN,
    private val stallWindowMs: Long = STALL_WINDOW_MS,
) {

    init {
        require(minStallMs >= 0L) { "minStallMs must be >= 0" }
        require(stallsToStepDown >= 1) { "stallsToStepDown must be >= 1" }
        require(stallWindowMs > 0L) { "stallWindowMs must be > 0" }
    }

    private var stallStartMs: Long? = null
    private val countedStalls = ArrayDeque<Long>()
    private var pendingStepDown: Boolean = false

    /** Buffering began; a second begin while one is open is the same stall. */
    fun noteBufferingStarted(nowMs: Long) {
        if (stallStartMs == null) stallStartMs = nowMs
    }

    /**
     * Buffering ended. Returns true when a step down is now due — the stall
     * just closed was long enough to count, and enough counted stalls sit
     * inside the window. A close with no open stall, or a stall shorter
     * than [MIN_STALL_MS], changes nothing. The due flag sticks until
     * [consumePendingStepDown] reads it, so a stall that ends between the
     * director's ticks is not lost.
     */
    fun noteBufferingEnded(nowMs: Long): Boolean {
        val since = stallStartMs ?: return pendingStepDown
        stallStartMs = null
        if (nowMs - since < minStallMs) return pendingStepDown
        countedStalls.addLast(nowMs)
        while (countedStalls.isNotEmpty() && nowMs - countedStalls.first() > stallWindowMs) {
            countedStalls.removeFirst()
        }
        if (countedStalls.size >= stallsToStepDown) {
            countedStalls.clear()
            pendingStepDown = true
        }
        return pendingStepDown
    }

    /** True when a step down is due; clears the flag, so one step costs one read. */
    fun consumePendingStepDown(): Boolean {
        val pending = pendingStepDown
        pendingStepDown = false
        return pending
    }

    /** Forget everything: a new title, or a manual quality change. */
    fun reset() {
        stallStartMs = null
        countedStalls.clear()
        pendingStepDown = false
    }

    companion object {
        /** A buffering episode shorter than this is a hiccup, not a stall. */
        const val MIN_STALL_MS = 2_000L

        /** Counted stalls this close together step the rung down once. */
        const val STALLS_TO_STEP_DOWN = 2

        /** Stalls further apart than this are not one pattern. */
        const val STALL_WINDOW_MS = 90_000L
    }
}
