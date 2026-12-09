package com.raddstream.app.player

/**
 * Player defaults (plan §5 step 10, P36): the two decisions the player must make
 * from the viewer's Settings switches, as pure functions so a JVM test can prove
 * them without a player, a service, or a DataStore.
 */

/**
 * Whether the END that just happened shows the autoplay-next countdown
 * card. Only a [NextEpisodeAction.NextBundleRequest] ever does, and only
 * while the autoplay-next switch is on: an in-file seek is the service's
 * own work, a calibration prompt is a question, and anything else is the
 * file ending. With the switch off, the episode ends straight on the
 * Next Episode button instead — no countdown ambush, no "Are you still
 * watching?". PL-8 (player polish): the countdown is a heads-up, not a
 * fuse — it never advances on its own, at zero it yields to the
 * EndedButtons, and the next episode starts only on an explicit tap.
 * This function still decides whether the countdown card appears at all.
 */
fun shouldAutoAdvance(autoplayNext: Boolean, action: NextEpisodeAction): Boolean =
    autoplayNext && action is NextEpisodeAction.NextBundleRequest

/** Seconds of warning before the countdown yields to the end buttons: long enough to read and cancel, short enough not to stall a binge. */
const val AUTOPLAY_COUNTDOWN_SECONDS = 10

/**
 * Session 153 — the HTTP timeouts on the player's own data source.
 *
 * Screenshot pass 3 (30 Nov 2026): the budgets above are the measured
 * resolve ceiling, not the plan's 6–12 s. A cold /api/v1/stream resolve
 * took 47.16 s live (One Piece S1E1, release 3545588 — Google usercontent
 * URL; the file itself is fine, Range 200 in 2.63 s), and the same call
 * minutes later took 0.01 s — a resolved_cache hit, so the old "a repeat
 * press costs the same again" (Session 153) is stale. The 25 s read
 * timeout fired while the 302 was still being minted, the 20 s watchdog
 * failed the attempt over, and the 30 s card gave up — all three below
 * the measured ceiling, so a playable link read as "Nothing playable".
 * The budgets are raised to the ceiling: read 60 s, watchdog 50 s,
 * give-up 60 s. The trade-off is real — a truly dead link now waits up
 * to 50 s before failover and 60 s before the give-up card — but the
 * alternative fails links that play. A 404 still fails over at once
 * (RedirectorLoadErrorPolicy: terminal), and the watchdog still bounds
 * a hung socket; only a slow-but-playing resolve gets the extra room.
 * Connect stays short: a host that will not connect at all is not worth
 * the start budget.
 */
const val MEDIA_CONNECT_TIMEOUT_MS: Int = 15_000
const val MEDIA_READ_TIMEOUT_MS: Int = 60_000

/**
 * One autoplay-next countdown, as pure state: the seconds left, and the tick
 * that moves it. [tick] returns null at zero — the moment the countdown
 * yields to the end buttons (PL-8: it never advances on its own) — so the
 * caller never has to compare against a magic number, and a JVM test can
 * run the whole countdown without a clock. A cancelled countdown is
 * simply dropped, never ticked.
 */
data class AutoplayCountdown(val secondsLeft: Int) {
    fun tick(): AutoplayCountdown? =
        if (secondsLeft > 1) copy(secondsLeft = secondsLeft - 1) else null

    companion object {
        fun start(): AutoplayCountdown = AutoplayCountdown(AUTOPLAY_COUNTDOWN_SECONDS)
    }
}

/** The rung playback starts on when the viewer never picked a default quality and no
 * device/network-aware default was computed for this ladder: the slow-network arm of
 * the auto default ([AutoDefaultQuality.SLOW_NETWORK_DEFAULT_BAND]), kept as the
 * fallback so a title still starts light when the device or the link is unknown. */
const val DEFAULT_START_BAND = "480p"

/**
 * Which path chose the start rung, so the next Revyl-style report can name
 * it instead of guessing from the rung alone. One log line per play start
 * carries this (PlayerViewModel.armQualityChoices and
 * PlaybackService.autoStartBundle log it); it is never logged per frame.
 */
enum class StartBandSource(val label: String) {
    /** The viewer tapped a rung — a decision, and it outranks everything. */
    TAPPED_RUNG("tapped rung"),

    /** The standing default band from Settings. */
    SETTINGS_DEFAULT("Settings default"),

    /** The device/network-aware auto default: phone 720p, tablet 1080p, slow link 480p. */
    AUTO_DEFAULT("auto default"),

    /** The server's staged start band — the winner's print, not a viewer choice. */
    STAGED_BAND("staged band"),

    /** The 480p start, when the viewer never picked a default at all. */
    FALLBACK_480P("480p fallback"),

    /** Last resort: the cheapest rung on the ladder — start light, climb on evidence. */
    CHEAPEST_RUNG("cheapest rung"),
}

/** The rung playback starts on, whether Auto may still move it, and which path chose it. */
data class StartBandDecision(
    val band: String,
    val auto: Boolean,
    val source: StartBandSource,
)

/**
 * The rung playback starts on, and whether Auto may still move it.
 *
 * Precedence, in order: (1) a rung the viewer tapped — a decision outranks
 * everything, including the Settings default and the auto default; (2) the
 * standing default band from Settings, but only when this staging is Auto
 * (the viewer tapped Play, not a rung) or the staged band is not a viewer
 * choice at all — a Settings default is a viewer choice, and the server's
 * staged band is not; (3) the auto default ([autoDefaultBand] — phone
 * 720p, tablet 1080p, slow link 480p), whenever Auto owns the start: the
 * server's staged start band is the server's best rung, not a viewer
 * choice, so the auto default outranks it — this is what stops an Auto
 * play from starting at 1080p on a phone; (4) the staged band, when no
 * auto default was supplied and the staged band is on this ladder; (5)
 * the 480p start, but only when the viewer never picked a default at all
 * and no auto default was supplied — most viewers start on SD, so
 * playback starts light unless the viewer said otherwise. The 480p start
 * is a first rung, not a decision: Auto stays on, so the switcher may
 * climb from 480p once the network proves it can feed a higher rung;
 * (6) the cheapest rung on the ladder — never the server's best-first
 * order, which would start at the top rung the policy exists to avoid.
 * A default band that is not on this ladder is ignored rather than
 * guessed at, and "auto" (or blank) means no default at all — which is
 * why [defaultBandSet] exists: a viewer who picked "Auto" in Settings
 * chose Auto, and must not be silently moved to 480p. Applying a fixed
 * default turns Auto off for this title: a fixed band is a decision, and
 * the director never moves a decision. The 480p start is not a decision
 * — it only names the first rung, so Auto stays on and the director arms
 * on it and climbs from there; the viewer can still switch up, or pick
 * a fixed rung, from the quality sheet.
 *
 * G5 (9 Dec 2026): the staged band is a viewer choice ONLY when the
 * staging says so ([stagedExplicit] — a Detail rung tap, or an in-player
 * rung tap). A Play-button staging carries the winner's print band with
 * `stagedAuto` false and `stagedExplicit` false, and an autoplay-next
 * successor does the same: neither is a tap, so the auto default
 * outranks the staged band there and Auto stays on. A tapped rung that
 * the quality gate filtered off this ladder no longer exists here, so
 * the start falls through to the auto default / 480p / cheapest rung
 * with Auto back on — the tap cannot be honoured on a rung that is
 * gone, and starting light is the honest fallback.
 */
fun resolveStartBandDetailed(
    stagedStartBand: String?,
    stagedAuto: Boolean,
    defaultBand: String,
    rungBands: List<String>,
    defaultBandSet: Boolean = true,
    autoDefaultBand: String? = null,
    stagedExplicit: Boolean = true,
): StartBandDecision {
    val default = defaultBand.trim().takeIf {
        it.isNotBlank() && !it.equals(LadderForScope.AUTO, ignoreCase = true)
    }?.takeIf { it in rungBands }
    val autoDefault = autoDefaultBand?.trim()?.takeIf { it.isNotBlank() && it in rungBands }
    val explicitTap = if (!stagedAuto && stagedExplicit) {
        stagedStartBand?.takeIf { it in rungBands }
    } else {
        null
    }
    return when {
        explicitTap != null -> StartBandDecision(explicitTap, false, StartBandSource.TAPPED_RUNG)
        default != null -> StartBandDecision(default, false, StartBandSource.SETTINGS_DEFAULT)
        autoDefault != null -> StartBandDecision(autoDefault, true, StartBandSource.AUTO_DEFAULT)
        stagedStartBand != null && stagedStartBand in rungBands ->
            StartBandDecision(stagedStartBand, true, StartBandSource.STAGED_BAND)
        !defaultBandSet && DEFAULT_START_BAND in rungBands ->
            StartBandDecision(DEFAULT_START_BAND, true, StartBandSource.FALLBACK_480P)
        rungBands.isNotEmpty() -> {
            val cheapest = rungBands.minByOrNull { AdaptiveQualitySwitcher.nominalBitrateFor(it) }
                ?: rungBands.first()
            StartBandDecision(cheapest, true, StartBandSource.CHEAPEST_RUNG)
        }
        else -> StartBandDecision(
            stagedStartBand ?: defaultBand,
            stagedAuto,
            if (stagedStartBand != null) StartBandSource.STAGED_BAND else StartBandSource.SETTINGS_DEFAULT,
        )
    }
}

fun resolveStartBand(
    stagedStartBand: String?,
    stagedAuto: Boolean,
    defaultBand: String,
    rungBands: List<String>,
    defaultBandSet: Boolean = true,
    autoDefaultBand: String? = null,
    stagedExplicit: Boolean = true,
): Pair<String, Boolean> {
    val decision = resolveStartBandDetailed(
        stagedStartBand = stagedStartBand,
        stagedAuto = stagedAuto,
        defaultBand = defaultBand,
        rungBands = rungBands,
        defaultBandSet = defaultBandSet,
        autoDefaultBand = autoDefaultBand,
        stagedExplicit = stagedExplicit,
    )
    return decision.band to decision.auto
}

/**
 * A1 (9 Dec 2026, player-universality): the video height a manual band pins
 * inside the manifest. A rung names a *source*; the master behind it still
 * carries several variants, and Media3 drops between them on bandwidth —
 * so picking "1080p" must also cap the variant height at 1080, or a slow
 * link silently plays 480p under a 1080p label. The ladder's own vocabulary
 * (2160p / 1080p / 720p / 480p / sd, see [AdaptiveQuality]) is the table;
 * any other "<n>p" band parses to its number, and anything unrecognised
 * returns null — an unknown band pins nothing rather than guessing a size.
 */
fun maxVideoHeightForBand(band: String?): Int? {
    val clean = band?.trim()?.lowercase() ?: return null
    return when (clean) {
        "2160p" -> 2160
        "1080p" -> 1080
        "720p" -> 720
        "480p", "sd" -> 480
        else -> clean.removeSuffix("p").toIntOrNull()?.takeIf { it in 144..4320 }
    }
}

/**
 * A1: the max video size a manual band pins — (maxWidth, maxHeight) for
 * [androidx.media3.common.TrackSelectionParameters.Builder.setMaxVideoSize].
 * The width is unconstrained: the "p" in a band names the height, and a
 * wider-than-16:9 variant at that height is still that band. Null when
 * the band is unknown, or when Auto owns the choice — null is "no pin".
 */
fun maxVideoSizeForBand(band: String?): Pair<Int, Int>? =
    maxVideoHeightForBand(band)?.let { Int.MAX_VALUE to it }

/**
 * A1: the (width, height) cap a quality choice installs, or null for "no
 * cap". A manual pick pins its band; Auto — and a band with no known
 * height — pins nothing, so Media3 adapts freely inside the manifest.
 * Pure so a JVM test can prove both halves without a player: a manual
 * 1080p pick writes the cap, re-selecting Auto clears it.
 */
fun manualVideoConstraint(auto: Boolean, band: String?): Pair<Int, Int>? =
    if (auto) null else maxVideoSizeForBand(band)

/**
 * A1: the live-variant label for the Quality sheet — "1080p · 5.8 Mbps",
 * "720p" when the manifest names no bitrate, or null when the player has
 * reported neither height nor bitrate yet. The sheet shows what is
 * actually playing, not just which rung was picked.
 */
fun playingVideoVariantLabel(height: Int?, bitrate: Int?): String? {
    val parts = listOfNotNull(
        height?.takeIf { it > 0 }?.let { "${it}p" },
        bitrate?.takeIf { it > 0 }?.let {
            "%.1f Mbps".format(java.util.Locale.US, it / 1_000_000f)
        },
    )
    return parts.joinToString(" · ").takeIf { it.isNotEmpty() }
}
