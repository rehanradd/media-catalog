package com.raddstream.app.player

import com.raddstream.app.player.audio.GainSplit
import com.raddstream.app.player.audio.splitTotalGain
import kotlin.math.roundToInt

/*
 * ─────────────────────────────────────────────────────────────────────────────
 *  THE WIRING LAYER — player state in, policy inputs out
 * ─────────────────────────────────────────────────────────────────────────────
 * The four policy classes next to this file (AudioBoost, AudioTrackMatcher,
 * AdaptiveQualitySwitcher, BingePreloader) are deliberately Android-free, and the
 * player around them is deliberately not. This file is the seam: it holds no rule of its
 * own beyond the two stated on the objects below (the audio-language reduction, the subtitle
 * `Off` row), only the reduction from what Media3 reports to what a rule consumes, plus
 * the small amount of state a rule needs but refuses to own (the fire-once set, the
 * staged ladder, "which rung are we actually playing").
 *
 * Everything here is plain Kotlin, so the seam itself is JVM-unit-testable:
 * PlayerPolicyBridgeTest exercises these reductions without a device.
 *
 * The rule that governs all of it: a value leaves this file only when the player can
 * really act on it. Where the platform caps a request, the cap is applied here and the
 * UI is given the honest sentence, never the aspiration.
 */

/**
 * One track reduced to what a language decision needs. Mirrors
 * [AudioCandidate] but is owned by the seam, because the player's own row type carries
 * a Media3 `TrackGroup` and a seam that needs a device to test is a seam nobody trusts.
 *
 * Audio in the name, language in the fields: a text track offers exactly the same three
 * facts (an address, a declared tag, a human label), so the subtitle preference reuses
 * these rows instead of growing a second row type that happens to have the same shape.
 */
data class AudioTrackRow(
    val id: String,
    val language: String? = null,
    val label: String? = null,
    val selected: Boolean = false,
    val supported: Boolean = true,
)

/**
 * The audio-language preference applied to real track lists: [pickPreferred] for
 * "what should be playing", [nextInCycle] for "what the cycle button does next".
 * Both delegate every judgement to [AudioTrackMatcher]; this object only converts.
 */
object AudioTrackPolicy {

    fun candidates(rows: List<AudioTrackRow>): List<AudioCandidate> =
        rows.map { AudioCandidate(it.id, it.language, it.label, it.selected, it.supported) }

    /** The id to select, or null meaning "leave the player's own choice alone". */
    fun pickPreferred(rows: List<AudioTrackRow>, preferred: String?, fallback: String? = null): String? =
        AudioTrackMatcher.match(candidates(rows), preferred, fallback)

    /**
     * B2 (player-universality): the BCP-47 tag for Media3's track
     * selector for this preference, or null when there is no standing
     * preference to hand over — the selector then keeps its own pick.
     */
    fun preferredAudioLanguageTag(preference: String?): String? =
        AudioTrackMatcher.preferredAudioLanguageTag(preference)

    /** The id to select when the user cycles, or null when cycling is not worth offering. */
    fun nextInCycle(rows: List<AudioTrackRow>, currentId: String?): String? =
        AudioTrackMatcher.cycle(candidates(rows), currentId)

    /** True when a cycle control would actually change the sound. */
    fun canCycle(rows: List<AudioTrackRow>): Boolean =
        rows.count { it.supported } >= 2

    /** The English name for a language tag, when this catalog knows it; null otherwise. */
    fun nameFor(tag: String?): String? = AudioTrackMatcher.displayName(tag)
}

/**
 * The three things the subtitle-language preference can honestly ask of the text tracks.
 *
 * Three, not two, because "Off" is a wish rather than an absence: the Settings row means
 * "no subtitles", which is an action with a visible result, while "nothing matched" means
 * the app has no business touching what the player already chose. Collapsing those two into
 * a nullable id would make one of them a lie.
 */
sealed interface SubtitleTrackDecision {
    /** Select this text track id — the preference found its track. */
    data class Select(val id: String) : SubtitleTrackDecision

    /** Disable text: the viewer asked for no subtitles. */
    data object TurnOff : SubtitleTrackDecision

    /** Change nothing — nothing matched, or the match is already playing. */
    data object LeaveAlone : SubtitleTrackDecision
}

/**
 * The subtitle-language preference applied to real text tracks.
 *
 * It owns NO string matching. [AudioTrackMatcher] already knows that a preference spelled
 * "Hindi" belongs to a track tagged "hi" and that a label saying "[IN]" counts while
 * "Surrounded" does not — none of that is specific to audio, and a second table for
 * subtitles would be a second thing free to disagree with the first. What is specific to
 * subtitles is the `Off` row, so that is the only judgement made here.
 */
object SubtitleTrackPolicy {

    /**
     * What to do with the text tracks for [preferred], as the viewer spelled it (a BCP-47
     * tag or a name typed into the chip row).
     *
     * Null, blank and the literal `Off` all mean turn text off. The storage contract maps
     * the chip's "Off" to null before it is written, so the literal check is not rescuing a
     * leaked value — it is this function refusing to assume which caller spelled off which way.
     */
    fun decide(rows: List<AudioTrackRow>, preferred: String?): SubtitleTrackDecision {
        val wanted = preferred?.trim()?.takeIf { it.isNotEmpty() && !it.equals(OFF, ignoreCase = true) }
            ?: return SubtitleTrackDecision.TurnOff
        val picked = AudioTrackMatcher.match(AudioTrackPolicy.candidates(rows), wanted)
            ?: return SubtitleTrackDecision.LeaveAlone
        return SubtitleTrackDecision.Select(picked)
    }

    /** The chip-row spelling of "no subtitles", matched case-insensitively above. */
    private const val OFF = "Off"
}

/**
 * [BingePreloader] plus the fire-once set its contract makes the CALLER own.
 *
 * The policy is stateless on purpose, and the player's progress tick is delivered
 * hundreds of times per episode, so somebody has to remember that this episode already
 * asked for its successor. That somebody is this class: [tick] returns a
 * [BingePreloadDecision.PrefetchNextHead] at most once per handle, for the whole life of
 * the planner. A new episode means a new bundle, which means [reset].
 *
 * It does not execute anything — the caller decides what "prefetch" can honestly mean on
 * the engine boundary it has.
 */
class BingePrefetchPlanner(
    private val preloader: BingePreloader = BingePreloader(),
) {

    private val requested = LinkedHashSet<String>()

    /** Handles this planner already asked for; exposed for diagnostics only. */
    fun alreadyRequested(): Set<String> = requested.toSet()

    fun tick(
        positionMs: Long,
        durationMs: Long,
        isSeries: Boolean,
        nextEpisodeHandle: String?,
    ): BingePreloadDecision {
        val decision = preloader.decide(
            BingePreloadState(positionMs, durationMs, isSeries, nextEpisodeHandle),
            requested,
        )
        if (decision is BingePreloadDecision.PrefetchNextHead) requested.add(decision.handle)
        return decision
    }

    fun reset() {
        requested.clear()
    }
}

/**
 * One rung of the server's ladder, in the shape Auto needs: the band name the switcher
 * reasons about, the opaque handle of ours that plays it, and that rung's own silent
 * runner-ups (handles only, never addresses).
 */
data class LadderRung(
    val band: String,
    val streamId: String,
    val backupHandles: List<String> = emptyList(),
    /** The server's own quality-only caption for this rung ("Full HD · X264"); null = show the band. */
    val label: String? = null,
    /**
     * 2-button detail (Nov 2026): the measured size of this rung's file,
     * for the in-player quality sheet. Null when the server never named
     * one — the sheet omits the size rather than inventing it.
     */
    val sizeBytes: Long? = null,
    /**
     * 2-button detail (Nov 2026): whether this rung is an HLS playlist
     * stream (plays in this app only) or a direct file (plays in any
     * app). Null when the copy was never probed — the sheet claims
     * neither rather than guessing.
     */
    val isHls: Boolean? = null,
    /**
     * G1 (9 Dec 2026): the per-URL request headers the server served for
     * this rung's winning copy — the player sends them verbatim. Empty
     * when the server sent none, which keeps the old behaviour exactly.
     */
    val headers: Map<String, String> = emptyMap(),
) {
    val usable: Boolean get() = band.isNotBlank() && streamId.isNotBlank()
}

/**
 * [AdaptiveQualitySwitcher] plus the two pieces of context it deliberately does not hold:
 * which rungs exist, and which rung the player is actually on right now.
 *
 * Two callers share one instance through [PlayerSessionStore.autoQuality]: the service
 * feeds samples and asks for a rung, the ViewModel only reads [currentBand] and
 * [estimateBps] to display. Hence the volatile fields — a UI read must never be allowed
 * to disagree with the service that is switching.
 */
class AutoQualityDirector(
    private val switcher: AdaptiveQualitySwitcher = AdaptiveQualitySwitcher(),
) {

    private var rungs: List<LadderRung> = emptyList()

    @Volatile
    private var auto: Boolean = false

    /** The phone's thermal state, set by the service's PowerManager listener (API 29+). */
    @Volatile
    var thermalStatus: ThermalStatus = ThermalStatus.NONE

    @Volatile
    private var band: String? = null

    /**
     * The stall step-down's one-way ceiling for this session: once repeated
     * stalls dropped the rung, Auto never climbs back above the rung it
     * dropped to — not while this title plays. Null until a stall step-down
     * fires; a new title or a manual quality change clears it.
     */
    private var sessionCeiling: String? = null

    /** Counts the buffering stalls that arm the step-down; reset per title. */
    private val stallTracker = StallStepDown()

    /**
     * When the last accepted real load sample arrived, in elapsed-realtime
     * milliseconds, passed in by the caller like the stall tracker's clock.
     * A fallback estimate is only fed while this is older than the quiet
     * window, so a real sample always takes precedence over the meter estimate.
     */
    private var lastRealSampleAtMs: Long = 0L

    /** The rung the director believes is playing, for the top-bar "Auto" label. */
    val currentBand: String? get() = band

    /** Smoothed throughput in bits/sec; 0 until a sample was accepted. */
    val estimateBps: Long get() = switcher.estimateBps

    /** Accepted samples in the switcher's ring — 0 means the estimate is not yet real. */
    val sampleCount: Int get() = switcher.acceptedSampleCount

    /**
     * Arm the director for one playback. [rungs] are the bands offered in the CURRENT
     * scope (server order), [startBand] the rung playback begins on, [auto] false when the
     * user picked a band by hand — a manual choice outranks any estimate, so the director
     * then reports [currentBand] and never proposes a move.
     *
     * Auto default (8 Dec 2026): when Auto is on, the director arms on the requested
     * start band — the device/network-aware default the ViewModel computed (phone
     * 720p, tablet 1080p, slow link 480p) — not the cheapest rung. Session 126
     * start-low armed on the cheapest rung so the first frame arrived fast; the
     * auto default supersedes it, and the step-up still climbs from evidence. A
     * start band missing from this ladder still falls back to the cheapest rung.
     */
    fun configure(rungs: List<LadderRung>, startBand: String?, auto: Boolean) {
        switcher.reset()
        stallTracker.reset()
        sessionCeiling = null
        lastRealSampleAtMs = 0L
        this.rungs = rungs.filter { it.usable }.distinctBy { it.band }
        this.auto = auto
        this.band = if (auto) {
            startBand?.takeIf { rungFor(it) != null }
                ?: this.rungs.minByOrNull { AdaptiveQualitySwitcher.nominalBitrateFor(it.band) }?.band
                ?: this.rungs.firstOrNull()?.band
        } else {
            startBand?.takeIf { rungFor(it) != null } ?: this.rungs.firstOrNull()?.band
        }
    }

    /** Disabled unless Auto is on and the ladder can actually move (two rungs minimum). */
    fun isEnabled(): Boolean = auto && rungs.size >= 2

    /**
     * G5 (9 Dec 2026): whether Auto owns the choice, independent of rung
     * count. A single-rung ladder can never move, so [isEnabled] is false
     * there — but the start still belongs to Auto, and the service's start
     * swap (PlaybackService.autoStartBundle) must still run on it: a
     * one-rung staged ladder (a gated 720p) must not leave the bundle
     * playing its server-best 1080p rendition unmodified. A manual choice
     * is false here, so a tapped rung never takes the swap path.
     */
    fun isAuto(): Boolean = auto

    /** Feed one measured transfer. Returns false when the sample was refused or unused. */
    fun push(bytes: Long, elapsedMs: Long, nowMs: Long): Boolean {
        if (!isEnabled()) return false
        val accepted = switcher.push(bytes, elapsedMs)
        if (accepted) lastRealSampleAtMs = nowMs
        return accepted
    }

    /**
     * Feed the bandwidth meter's estimate as a FALLBACK sample (A4): a
     * fully-buffered progressive file loads nothing, so no load sample
     * arrives and the director's picture freezes. The estimate is only
     * accepted when no real load sample arrived within [quietForMs] — a
     * real sample always takes precedence, because [push] refreshes the
     * clock on every accepted transfer. A fallback sample is still a
     * sample in the switcher's ring, so the existing thresholds govern
     * any move: a healthy estimate holds the rung, and only an estimate
     * below the current rung's needs, sustained for the switcher's full
     * confirmation window, steps it down. Returns false when refused.
     */
    fun pushFallbackEstimate(bps: Long, nowMs: Long, quietForMs: Long): Boolean {
        if (!isEnabled()) return false
        if (bps <= 0L) return false
        if (nowMs - lastRealSampleAtMs < quietForMs) return false
        return switcher.pushEstimate(bps)
    }

    /** Buffering began mid-playback; ignored while Auto is off or no stall is being counted. */
    fun noteBufferingStarted(nowMs: Long) {
        if (isEnabled()) stallTracker.noteBufferingStarted(nowMs)
    }

    /** Buffering ended mid-playback; a long-enough stall counts toward the step-down. */
    fun noteBufferingEnded(nowMs: Long) {
        if (isEnabled()) stallTracker.noteBufferingEnded(nowMs)
    }

    /**
     * The rung a stall step-down wants now, or null when no step is due. A step is
     * due once the tracker counted enough stalls inside its window ([StallStepDown]):
     * the answer is one rung below the rung now playing, and taking it installs the
     * session ceiling at that rung — Auto never climbs back above it this title.
     * Null at the bottom of the ladder (nothing below to step to) and while Auto is
     * off; a manual band never moves on a stall.
     */
    fun stallStepDownTarget(): String? {
        if (!isEnabled()) return null
        if (!stallTracker.consumePendingStepDown()) return null
        val lower = lowerRungThan(band) ?: return null
        sessionCeiling = lower.band
        return lower.band
    }

    /**
     * Which rung Auto wants now, updating [currentBand] to the answer. Null when nothing
     * is armed. Calling this repeatedly is safe: the switcher's hysteresis keeps returning
     * the current rung inside the dead zone, which is what stops oscillation. The thermal
     * cap (Session 126) is applied after the pick, and only to a CLIMB: a hot phone never
     * climbs to a rung it cannot sustain, but the cap never forces a step down on its own
     * — a downgrade is the switcher's decision, on measured throughput, so playback is
     * never yanked down the moment the phone gets warm. The stall ceiling is applied
     * the same way, and to every pick, not just climbs: once repeated stalls dropped
     * the rung, the pick is capped at the rung it dropped to, so the switcher's
     * climb cannot undo the step-down in the same session.
     */
    fun targetBand(): String? {
        if (!isEnabled()) return band
        val next = switcher.pickBand(rungs.map { it.band }, band, true) ?: return band
        val current = band
        val capped = if (current == null ||
            AdaptiveQualitySwitcher.nominalBitrateFor(next) > AdaptiveQualitySwitcher.nominalBitrateFor(current)
        ) {
            ThermalCap.apply(next, ThermalCap.maxBandFor(thermalStatus))
        } else {
            next
        }
        band = ThermalCap.apply(capped, sessionCeiling)
        return band
    }

    /**
     * Correct the director to the truth from outside: the rung actually playing after a
     * switch that was refused, or after a failover moved playback by itself. Does not
     * discard the throughput history — the network picture is still valid, only the rung
     * assumption was wrong.
     */
    fun markPlaying(playingBand: String?) {
        band = playingBand?.takeIf { rungFor(it) != null } ?: band
    }

    fun rungFor(band: String?): LadderRung? = if (band == null) null else rungs.firstOrNull { it.band == band }

    /**
     * Salaar (2026-11-12): the best rung strictly below [band] — the step-down
     * target when the rung now playing is refused (the quality gate's 402). The
     * rungs arrive in server order, but the pick is by nominal bitrate, so an
     * unordered ladder still steps down to the highest rung cheaper than the
     * current one, never sideways and never up. Null when nothing below exists
     * (or the band is unknown), so the caller falls back to the failover plan.
     */
    fun lowerRungThan(band: String?): LadderRung? {
        val current = band?.let { AdaptiveQualitySwitcher.nominalBitrateFor(it) } ?: return null
        return rungs
            .filter { AdaptiveQualitySwitcher.nominalBitrateFor(it.band) < current }
            .maxByOrNull { AdaptiveQualitySwitcher.nominalBitrateFor(it.band) }
    }

    /** The handle of ours that plays [band]; null when that rung is not in this scope. */
    fun handleFor(band: String?): String? = rungFor(band)?.streamId

    /** Forget the throughput picture; call when a new media item starts. */
    fun reset() {
        switcher.reset()
        stallTracker.reset()
        sessionCeiling = null
    }
}

/**
 * Thermal states, mirroring `PowerManager`'s thermal-status values without importing
 * Android — the policy stays JVM-testable and the service translates the platform
 * constant into one of these. Only the two hot states cap the ladder: a warm phone
 * (LIGHT) is not a reason to drop quality, and the cap is a ceiling on climbs, never
 * a forced step down.
 */
enum class ThermalStatus { NONE, LIGHT, MODERATE, SEVERE, CRITICAL }

/**
 * Thermal-aware ABR cap (Session 126, research item 15 — low-end tuning). A phone that
 * is already throttling should not be asked to decode 2160p: the cap holds Auto at
 * 720p while MODERATE and 480p while SEVERE or CRITICAL, and lifts again when the phone
 * cools. The cap is applied in [AutoQualityDirector.targetBand] after the pick, so it
 * never disturbs the switcher's hysteresis — it only refuses a climb the phone cannot
 * sustain, and a manual band is untouched (the user asked for it).
 */
object ThermalCap {

    /** The highest band Auto may climb to at this status, or null when uncapped. */
    fun maxBandFor(status: ThermalStatus): String? = when (status) {
        ThermalStatus.SEVERE, ThermalStatus.CRITICAL -> "480p"
        ThermalStatus.MODERATE -> "720p"
        else -> null
    }

    /** The lower of [band] and [cap] by nominal bitrate; [band] untouched when uncapped. */
    fun apply(band: String, cap: String?): String {
        if (cap == null) return band
        return if (AdaptiveQualitySwitcher.nominalBitrateFor(band) <= AdaptiveQualitySwitcher.nominalBitrateFor(cap)) {
            band
        } else {
            cap
        }
    }
}

/**
 * The 0..2 boost level translated into the two handles the platform actually
 * offers, plus the honest sentence about what they mean.
 *
 * `Player.setVolume` is documented 0..1, so a "200%" request cannot be met
 * by the player alone. MX idea #8 built the software gain stage the old
 * comment waited for ([EnhancementAudioProcessor], in the sink chain): the
 * part of the level at or below unity goes to the player, the excess above
 * unity goes to the processor as a 1..2× gain, and the product is exactly
 * the requested level. A viewer at 60% who asks for 150% gets 90% from the
 * player and the remaining 1.5× from the processor — the boost is
 * completely real now, including past the ceiling. [AudioBoost.plan] still
 * models the 0..2 range and its dB excess untouched; this object is where
 * that model meets the two sinks.
 *
 * AND THE CONTROL DOES NOT OFFER THE DEAD ZONE: a caption can explain a dead range, but a
 * thumb the viewer can drag to 170% while the sound cannot change is still a promise the build
 * breaks on every drag. [MAX_OFFERED_LEVEL] is the ceiling the sliders and setters use, so
 * what a viewer can ask for is exactly what this build can apply.
 */
object AudioBoostUi {

    /** True since MX #8: the enhancement processor applies the dB excess. */
    const val SOFTWARE_GAIN_AVAILABLE: Boolean = true

    /**
     * The highest level a control may offer. With the software gain stage
     * that is the full 0..2 model: 200%, the MX Player ceiling.
     */
    val MAX_OFFERED_LEVEL: Float =
        if (SOFTWARE_GAIN_AVAILABLE) AudioBoost.MAX else AudioBoost.BASELINE

    /** A raw request reduced to the offered range: the sanitiser every setter, label and store write uses. */
    fun offeredLevel(level: Float): Float =
        AudioBoost.clampLevel(level).coerceAtMost(MAX_OFFERED_LEVEL)

    /** The single value that is legal for `Player.setVolume`, always within 0..1. */
    fun effectivePlayerGain(level: Float, userVolume: Float): Float {
        // clampLevel already kills a non-finite level, and a non-finite volume falls back to
        // unity, so the product below is always finite and its clamp is the player's contract.
        val safeVolume = if (userVolume.isFinite()) userVolume.coerceIn(0f, 1f) else 1f
        return (AudioBoost.clampLevel(level) * safeVolume).coerceIn(0f, 1f)
    }

    /**
     * The split of one requested level into the player half and the
     * processor half (see [splitTotalGain]): the player half is what
     * [effectivePlayerGain] returns, the processor half is the excess.
     * The two multiply back to exactly the requested total.
     */
    fun splitGain(level: Float, userVolume: Float): GainSplit {
        val safeVolume = if (userVolume.isFinite()) userVolume.coerceIn(0f, 1f) else 1f
        return splitTotalGain(AudioBoost.clampLevel(level) * safeVolume)
    }

    /** Percent actually applied to the player, for the caption and the HUD. */
    fun appliedPercent(level: Float, userVolume: Float): Int =
        (effectivePlayerGain(level, userVolume) * 100f).roundToInt()

    /** Percent actually applied in total — player gain × software gain. */
    fun appliedTotalPercent(level: Float, userVolume: Float): Int {
        val split = splitGain(level, userVolume)
        return (split.playerGain * split.dspGain * 100f).roundToInt()
    }

    /** Requested percent, clamped exactly as the policy clamps it. */
    fun requestedPercent(level: Float): Int = (AudioBoost.clampLevel(level) * 100f).roundToInt()

    /**
     * User-facing caption. The applied total is the requested level now —
     * the software gain stage applies the excess the player cannot — so
     * the caption states the applied percent and nothing else.
     */
    fun honestSummary(level: Float, userVolume: Float): String =
        "Volume ${appliedTotalPercent(level, userVolume)}%"
}
