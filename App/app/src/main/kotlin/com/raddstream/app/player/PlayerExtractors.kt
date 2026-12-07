@file:OptIn(UnstableApi::class)

package com.raddstream.app.player

import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.extractor.DefaultExtractorsFactory
import androidx.media3.extractor.Extractor
import androidx.media3.extractor.ExtractorsFactory
import androidx.media3.extractor.mkv.MatroskaExtractor

/**
 * The Matroska flags the app player runs with.
 *
 * Salaar (2026-11-13, Session 156): the winner file is a 973 MB MKV
 * muxed by mkvmerge v4.9.1 with its Cues element at the tail (offset
 * 973,456,222, found by reading the SeekHead). By default Media3's
 * MatroskaExtractor seeks to those cues while preparing, so on a host
 * that ignores Range the player must skip-by-read the whole file to get
 * there — minutes of downloading before the first frame — and the 20 s
 * start watchdog fires first. With [MatroskaExtractor.FLAG_DISABLE_SEEK_FOR_CUES]
 * the extractor never seeks for cues and starts from the first cluster at
 * once; the trade-off is that a tail-cued MKV becomes unseekable, which
 * the extractor reports in its seek map. Well-muxed MKVs (cues before
 * the first cluster) and every non-MKV container are unaffected: the
 * flag only disables the cue seek, it does not change what is decoded.
 * Proven by [PlayerExtractorsTest] driving the real extractor over a
 * synthetic tail-cued MKV: unflagged it seeks to 973,456,274 and emits
 * no sample; flagged it seeks nowhere and emits a sample.
 */
@OptIn(UnstableApi::class)
internal val playerMatroskaExtractorFlags: Int =
    MatroskaExtractor.FLAG_DISABLE_SEEK_FOR_CUES

/**
 * The flagged extractors factory for network playback. One place, so
 * the flag above is the same object the player and the test both drive —
 * [buildSchemeAwarePlayerExtractorsFactory] hands it (for network
 * addresses) to the player's media source factory at build time.
 */
@OptIn(UnstableApi::class)
fun buildPlayerExtractorsFactory(): DefaultExtractorsFactory =
    DefaultExtractorsFactory()
        .setMatroskaExtractorFlags(playerMatroskaExtractorFlags)

/** Schemes that address a file on this device, not the network. */
private val LOCAL_MEDIA_SCHEMES = setOf("content", "file")

/**
 * Device-proof seek failure (7 Dec 2026, Revyl build 2811): the Toy
 * Story 5 720p download is Matroska in a `.mp4`-named file, its Cues at
 * byte 491,937,259 of 492,023,590 (99.98% — tail-cued, proven from the
 * live stream's SeekHead). The flagged factory above makes that file
 * unseekable, so every seek surface died at once on the downloaded
 * copy — the +10 buttons and the scrubber did nothing on all four
 * paths, while the streamed path had already been dimmed honestly by
 * PL-13. The flag exists for one reason only: a Range-ignoring host
 * makes the cue seek cost minutes of downloading before the first
 * frame. A local file has no host — seeking it is a free local read —
 * so local URIs get a plain factory and keep their cues, while every
 * network address keeps the flag and the Salaar protection with it.
 * The scheme decides, never the extension: the downloaded file is
 * named `.mp4` and its bytes are Matroska.
 */
@OptIn(UnstableApi::class)
internal class SchemeAwarePlayerExtractorsFactory : ExtractorsFactory {

    private val networkFactory = buildPlayerExtractorsFactory()
    private val localFactory = DefaultExtractorsFactory()

    override fun createExtractors(
        uri: Uri,
        responseHeaders: Map<String, List<String>>,
    ): Array<Extractor> {
        val factory = if (uri.scheme?.lowercase() in LOCAL_MEDIA_SCHEMES) {
            localFactory
        } else {
            networkFactory
        }
        return factory.createExtractors(uri, responseHeaders)
    }

    /**
     * The no-address variant: with no URI there is no scheme to decide
     * on, so the flagged factory answers — the same behaviour as before
     * this class existed.
     */
    override fun createExtractors(): Array<Extractor> =
        networkFactory.createExtractors()
}

/**
 * The factory [PlaybackService] hands to its media source factory: the
 * cue-seek flag for network addresses, a plain factory for files on
 * this device — so a downloaded tail-cued MKV stays seekable.
 */
@OptIn(UnstableApi::class)
fun buildSchemeAwarePlayerExtractorsFactory(): ExtractorsFactory =
    SchemeAwarePlayerExtractorsFactory()
