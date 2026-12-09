package com.raddstream.app.player

import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MimeTypes
import androidx.media3.common.TrackGroup
import androidx.media3.common.Tracks
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * A2 (9 Dec 2026): the in-manifest half of an Auto rung move.
 *
 * The rule being pinned: when the target height is already in the master, the move
 * is an override, not a handle swap — so [InManifestVariant.overrideForHeight]
 * must return the pin for that height. When the height is absent, it must return
 * null, which is the service's cue to take the handle-swap path instead. The
 * service wiring (override applied, no `loadRenditionOf` call) is not reachable
 * from a JVM test — the service holds a real player — so these tests pin the
 * decision the wiring acts on.
 */
class InManifestVariantTest {

    private fun videoFormat(height: Int, bitrate: Int) =
        Format.Builder()
            .setId("v$height-$bitrate")
            .setSampleMimeType(MimeTypes.VIDEO_H264)
            .setHeight(height)
            .setPeakBitrate(bitrate)
            .build()

    private fun audioFormat() =
        Format.Builder()
            .setId("a0")
            .setSampleMimeType(MimeTypes.AUDIO_AAC)
            .build()

    /** A manifest whose video group holds one variant per (height, bitrate) pair. */
    private fun tracks(
        video: List<Pair<Int, Int>>,
        includeAudio: Boolean = false,
        support: Int = C.FORMAT_HANDLED,
    ): Tracks {
        val videoGroup = TrackGroup(
            *video.map { (height, bitrate) -> videoFormat(height, bitrate) }.toTypedArray(),
        )
        val groups = mutableListOf(
            Tracks.Group(
                videoGroup,
                /* adaptiveSupported= */ true,
                IntArray(video.size) { support },
                BooleanArray(video.size),
            ),
        )
        if (includeAudio) {
            val audioGroup = TrackGroup(audioFormat())
            groups += Tracks.Group(
                audioGroup,
                /* adaptiveSupported= */ false,
                intArrayOf(C.FORMAT_HANDLED),
                booleanArrayOf(false),
            )
        }
        return Tracks(groups)
    }

    @Test
    fun `band names map to pixel heights`() {
        assertEquals(2160, InManifestVariant.heightForBand("2160p"))
        assertEquals(1080, InManifestVariant.heightForBand("1080p"))
        assertEquals(720, InManifestVariant.heightForBand("720p"))
        assertEquals(480, InManifestVariant.heightForBand("480p"))
    }

    @Test
    fun `band names without a pixel height map to null`() {
        assertNull(InManifestVariant.heightForBand("sd"))
        assertNull(InManifestVariant.heightForBand("auto"))
        assertNull(InManifestVariant.heightForBand("unspecified"))
        assertNull(InManifestVariant.heightForBand("4k"))
        assertNull(InManifestVariant.heightForBand(""))
    }

    @Test
    fun `band names are trimmed and case-insensitive`() {
        assertEquals(720, InManifestVariant.heightForBand(" 720P "))
    }

    @Test
    fun `a variant at the target height is pinned, so no handle swap happens`() {
        val manifest = tracks(listOf(1080 to 6_000_000, 720 to 3_000_000, 480 to 1_200_000))
        val override = InManifestVariant.overrideForHeight(manifest, 720)
        assertNotNull(override)
        assertEquals(listOf(1), override!!.trackIndices)
    }

    @Test
    fun `a height the master does not carry returns null, so the handle swap still happens`() {
        val manifest = tracks(listOf(1080 to 6_000_000, 480 to 1_200_000))
        assertNull(InManifestVariant.overrideForHeight(manifest, 720))
    }

    @Test
    fun `audio groups are ignored, even beside the video group`() {
        val manifest = tracks(
            listOf(1080 to 6_000_000, 720 to 3_000_000),
            includeAudio = true,
        )
        val override = InManifestVariant.overrideForHeight(manifest, 720)
        assertNotNull(override)
        assertEquals(listOf(1), override!!.trackIndices)
    }

    @Test
    fun `an audio-only manifest returns null`() {
        val audioGroup = TrackGroup(audioFormat())
        val manifest = Tracks(
            listOf(
                Tracks.Group(
                    audioGroup,
                    /* adaptiveSupported= */ false,
                    intArrayOf(C.FORMAT_HANDLED),
                    booleanArrayOf(false),
                ),
            ),
        )
        assertNull(InManifestVariant.overrideForHeight(manifest, 720))
    }

    @Test
    fun `two variants at one height pin the highest-bitrate copy`() {
        val manifest = tracks(listOf(720 to 1_000_000, 720 to 3_000_000, 480 to 1_200_000))
        val override = InManifestVariant.overrideForHeight(manifest, 720)
        assertNotNull(override)
        assertEquals(listOf(1), override!!.trackIndices)
    }

    @Test
    fun `the override names the video group it pins`() {
        val videoGroup = TrackGroup(videoFormat(1080, 6_000_000), videoFormat(720, 3_000_000))
        val manifest = Tracks(
            listOf(
                Tracks.Group(
                    videoGroup,
                    /* adaptiveSupported= */ true,
                    intArrayOf(C.FORMAT_HANDLED, C.FORMAT_HANDLED),
                    booleanArrayOf(false, false),
                ),
            ),
        )
        val override = InManifestVariant.overrideForHeight(manifest, 720)
        assertEquals(videoGroup, override?.mediaTrackGroup)
    }

    @Test
    fun `an unsupported variant at the height is never pinned`() {
        val manifest = tracks(
            listOf(720 to 3_000_000),
            support = C.FORMAT_UNSUPPORTED_SUBTYPE,
        )
        assertNull(InManifestVariant.overrideForHeight(manifest, 720))
    }

    @Test
    fun `empty tracks return null`() {
        assertNull(InManifestVariant.overrideForHeight(Tracks.EMPTY, 720))
    }
}
