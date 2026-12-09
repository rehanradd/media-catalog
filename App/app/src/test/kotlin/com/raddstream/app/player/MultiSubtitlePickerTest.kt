package com.raddstream.app.player

import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.util.UnstableApi
import com.raddstream.app.player.subtitle.SubtitleFile
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * G7 — the multi-subtitle picker, at both ends of the split.
 *
 * Native tracks (TTML and friends) ride one [MediaItem] with one
 * [MediaItem.SubtitleConfiguration] each, and the user picks among them in
 * the Captions menu — that half is proven by
 * [nativeSubtitleTracksAttachToOneMediaItemWithLanguagesSet]. Overlay
 * tracks (SRT/VTT/ASS) cannot ride the MediaItem, so they get picker rows
 * of their own ([bundleSubtitleOptions]) and a switch is a cached file
 * swap, never a media-item rebuild — proven by
 * [switchingBundleLanguagesNeverRefetchesAndNeverRebuilds]. The ViewModel
 * has eight injected deps and no fakes anywhere in the repo, so the
 * switch is proven here at the seam the ViewModel calls, not through the
 * ViewModel itself: the cache class holds no player, no controller and
 * no MediaItem reference, so a switch through it cannot reload anything.
 */
@OptIn(UnstableApi::class)
@RunWith(RobolectricTestRunner::class)
class MultiSubtitlePickerTest {

    private val handle = "https://raddstream.duckdns.org/api/v1/stream?id=abc123"

    private fun sub(language: String?, format: String?, url: String?) =
        SubtitleTrackInfo(language = language, url = url, format = format)

    private fun itemFor(tracks: TracksInfo): MediaItem {
        val rendition = PlaybackRendition(
            playback = PlaybackInfo(playUrl = handle),
            tracks = tracks,
        )
        return PlaybackMediaItemFactory.build(
            rendition = rendition,
            target = PlayTarget(),
            title = "Test Title",
            externalSubtitles = PlaybackMediaItemFactory.externalsFromTracks(tracks),
        )
    }

    // ── native: all tracks on one MediaItem, languages set ─────────────────────

    @Test
    fun nativeSubtitleTracksAttachToOneMediaItemWithLanguagesSet() {
        val tracks = TracksInfo(
            subtitles = listOf(
                sub("en", "ttml", "https://example.invalid/en.ttml"),
                sub("hi", "ttml", "https://example.invalid/hi.ttml"),
                sub("fr", "dfxp", "https://example.invalid/fr.ttml"),
                // SRT rides the overlay picker, not the MediaItem — it is
                // listed by bundleSubtitleOptions below, never here.
                sub("ur", "srt", "https://example.invalid/ur.srt"),
            ),
        )
        val configs = itemFor(tracks).localConfiguration?.subtitleConfigurations
            ?: error("expected a local configuration")

        assertEquals("only the native tracks ride the MediaItem", 3, configs.size)
        // The config label is the raw declared tag ("en") — the sheet
        // turns it into "English" at display time (displayAudioName).
        val byLabel = configs.associateBy { it.label }
        val english = byLabel["en"] ?: error("expected an English config")
        val hindi = byLabel["hi"] ?: error("expected a Hindi config")
        val french = byLabel["fr"] ?: error("expected a French config")
        // The language tag itself — the gap this fix closes: before it,
        // every native config carried no language at all.
        assertEquals(AudioTrackMatcher.canonicalLanguageCode("en"), english.language)
        assertEquals(AudioTrackMatcher.canonicalLanguageCode("hi"), hindi.language)
        assertEquals(AudioTrackMatcher.canonicalLanguageCode("fr"), french.language)
        assertEquals(MimeTypes.APPLICATION_TTML, english.mimeType)
        assertEquals(MimeTypes.APPLICATION_TTML, hindi.mimeType)
        assertEquals(MimeTypes.APPLICATION_TTML, french.mimeType)
    }

    @Test
    fun aNativeTrackWithNoDeclaredLanguageAttachesWithoutOne() {
        val tracks = TracksInfo(
            subtitles = listOf(sub(null, "ttml", "https://example.invalid/und.ttml")),
        )
        val configs = itemFor(tracks).localConfiguration?.subtitleConfigurations
            ?: error("expected a local configuration")
        assertEquals(1, configs.size)
        assertNull("no language declared means no language set, not a guess", configs[0].language)
        assertEquals("Subtitles", configs[0].label)
    }

    // ── overlay picker: every language listed ──────────────────────────────────

    @Test
    fun allBundleSubtitleLanguagesAreOfferedToThePicker() {
        val tracks = TracksInfo(
            subtitles = listOf(
                sub("en", "srt", "https://example.invalid/en.srt"),
                sub("hi", "vtt", "https://example.invalid/hi.vtt"),
                sub("ur", "ass", "https://example.invalid/ur.ass"),
                // TTML rides the MediaItem natively — not an overlay row.
                sub("fr", "ttml", "https://example.invalid/fr.ttml"),
                // No URL can never be fetched — dropped, not listed.
                sub("de", "srt", null),
                sub("es", "srt", "   "),
            ),
        )
        val options = bundleSubtitleOptions(tracks)

        assertEquals(listOf("bundle-sub-0", "bundle-sub-1", "bundle-sub-2"), options.map { it.id })
        assertEquals(listOf("en", "hi", "ur"), options.map { it.language })
        // Row labels are the raw declared tags — the sheet turns them into
        // "English" / "Hindi" / "Urdu" at display time (displayAudioName).
        assertEquals(listOf("en", "hi", "ur"), options.map { it.label })
    }

    // ── overlay picker: switching is a cache swap, never a rebuild ─────────────

    @Test
    fun switchingBundleLanguagesNeverRefetchesAndNeverRebuilds() = runBlocking {
        val english = BundleSubtitleOption("bundle-sub-0", "en", "English", "https://example.invalid/en.srt", "srt")
        val hindi = BundleSubtitleOption("bundle-sub-1", "hi", "Hindi", "https://example.invalid/hi.vtt", "vtt")
        val loads = mutableListOf<String>()
        val files = BundleSubtitleFiles { option ->
            loads.add(option.url)
            SubtitleFile(emptyList())
        }

        val firstEnglish = files.fileFor(english)
        val firstHindi = files.fileFor(hindi)
        val secondEnglish = files.fileFor(english)

        // Each language fetched exactly once, however often it is picked.
        assertEquals(listOf(english.url, hindi.url), loads)
        // The switch back hands back the SAME parsed file — no re-fetch,
        // and nothing here can rebuild a media item: this class holds no
        // player, no controller and no MediaItem reference at all.
        assertSame(firstEnglish, secondEnglish)
        assertTrue(firstHindi !== firstEnglish)
    }

    @Test
    fun aFailedBundleLoadIsNotCachedSoARetryRefetches() = runBlocking {
        val english = BundleSubtitleOption("bundle-sub-0", "en", "English", "https://example.invalid/en.srt", "srt")
        var attempts = 0
        val files = BundleSubtitleFiles { _ ->
            attempts++
            if (attempts == 1) null else SubtitleFile(emptyList())
        }

        assertNull(files.fileFor(english))
        assertTrue(files.fileFor(english) != null)
        assertEquals("the failed first attempt must not poison the cache", 2, attempts)
    }
}
