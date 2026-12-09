package com.raddstream.app.player

import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.Tracks
import androidx.media3.common.util.UnstableApi

/**
 * A2 (9 Dec 2026, player universality): the in-manifest half of an Auto rung move.
 *
 * Every Auto move used to be a reload — new item, prepare, seek — even when the master
 * already playing contains a variant at the target band, which Media3 would have
 * switched to for free. This object answers the one question that decides which path
 * a move takes: is the target height already inside the current manifest?
 *
 * Pure and JVM-testable: it reads only [Tracks], never the player. The service owns
 * the wiring — applying the override, the director bookkeeping, and clearing the pin
 * when a new item loads — see [PlaybackService.switchRungTo].
 */
@OptIn(UnstableApi::class)
internal object InManifestVariant {

    /**
     * Pixel height a band name asks for — "720p" → 720. Null when the band names no
     * pixel height: "sd", "auto", "unspecified", or a name this client does not know.
     * Null is the caller's cue to take the handle-swap path instead.
     */
    fun heightForBand(band: String): Int? {
        val digits = band.trim().lowercase().removeSuffix("p")
        return digits.toIntOrNull()?.takeIf { it > 0 }
    }

    /**
     * The override that pins the variant at [targetHeight] inside [tracks], or null
     * when no video variant plays at that height. When several variants share the
     * height, the highest-bitrate one wins — same band, best copy. An unsupported
     * variant is never pinned: the device cannot decode it, so it is not a move
     * target at all. Null is the caller's cue to take the handle-swap path instead:
     * the band is not in this master.
     */
    fun overrideForHeight(tracks: Tracks, targetHeight: Int): TrackSelectionOverride? {
        var best: TrackSelectionOverride? = null
        var bestBitrate = Int.MIN_VALUE
        for (group in tracks.groups) {
            if (group.type != C.TRACK_TYPE_VIDEO) continue
            for (i in 0 until group.length) {
                if (!group.isTrackSupported(i)) continue
                val format = group.getTrackFormat(i)
                if (format.height == targetHeight && format.bitrate > bestBitrate) {
                    bestBitrate = format.bitrate
                    best = TrackSelectionOverride(group.mediaTrackGroup, listOf(i))
                }
            }
        }
        return best
    }
}
