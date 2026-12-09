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
 * The rung playback starts on, and whether Auto may still move it.
 *
 * Precedence, in order: (1) a rung the viewer tapped on the detail screen — a
 * decision outranks everything; (2) the standing default band from Settings, but
 * only when this staging is Auto (the viewer tapped Play, not a rung) and the band
 * is actually on this ladder; (3) the auto default ([autoDefaultBand] — phone
 * 720p, tablet 1080p, slow link 480p), but only when this staging is Auto and no
 * viewer default named a band: the server's staged start band is the server's
 * best rung, not a viewer choice, so the auto default outranks it; (4) the staged
 * band Auto resolved; (5) the standing default band, when this staging is not
 * Auto; (6) the auto default, when the viewer never picked a default at all
 * ([defaultBandSet] is false) and this ladder has no staged band; (7) the 480p
 * start, but only when the viewer never picked a default at all and no auto
 * default was supplied — most viewers start on SD, so playback starts light
 * unless the viewer said otherwise. The 480p start is a first rung, not a
 * decision: Auto stays on, so the switcher may climb from 480p once the network
 * proves it can feed a higher rung; (8) the first rung, when nothing else named
 * one. A default band that is not on this ladder is ignored rather than guessed
 * at, and "auto" (or blank) means no default at all — which is why
 * [defaultBandSet] exists: a viewer who picked "Auto" in Settings chose Auto,
 * and must not be silently moved to 480p. Applying a fixed default turns Auto
 * off for this title: a fixed band is a decision, and the director never moves a
 * decision. The 480p start is not a decision — it only names the first rung, so
 * Auto stays on and the director arms on it and climbs from there; the viewer
 * can still switch up, or pick a fixed rung, from the quality sheet.
 */
fun resolveStartBand(
    stagedStartBand: String?,
    stagedAuto: Boolean,
    defaultBand: String,
    rungBands: List<String>,
    defaultBandSet: Boolean = true,
    autoDefaultBand: String? = null,
): Pair<String, Boolean> {
    val default = defaultBand.trim().takeIf {
        it.isNotBlank() && !it.equals(LadderForScope.AUTO, ignoreCase = true)
    }?.takeIf { it in rungBands }
    val autoDefault = autoDefaultBand?.trim()?.takeIf { it.isNotBlank() && it in rungBands }
    return when {
        stagedAuto && default != null -> default to false
        stagedAuto && autoDefault != null -> autoDefault to true
        stagedStartBand != null && stagedStartBand in rungBands -> stagedStartBand to stagedAuto
        default != null -> default to false
        !defaultBandSet && autoDefault != null -> autoDefault to true
        !defaultBandSet && DEFAULT_START_BAND in rungBands -> DEFAULT_START_BAND to true
        rungBands.isNotEmpty() -> rungBands.first() to stagedAuto
        else -> (stagedStartBand ?: defaultBand) to stagedAuto
    }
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
