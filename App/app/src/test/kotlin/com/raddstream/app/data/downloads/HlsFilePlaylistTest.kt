package com.raddstream.app.data.downloads

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The pure HLS parsing behind the HLS-to-file downloader (9 Dec 2026, AirFlix pattern):
 * master variants, VOD detection, segment/key/byte-range parsing, and the playlist
 * signature the resume trusts. No networking here — the transfer loop is pinned by
 * [HlsFileDownloaderTest].
 */
class HlsFilePlaylistTest {

    private val master = """
        #EXTM3U
        #EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360
        low.m3u8
        #EXT-X-STREAM-INF:BANDWIDTH=2400000,RESOLUTION=1280x720
        mid.m3u8
        #EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080
        high.m3u8
    """.trimIndent()

    private val media = """
        #EXTM3U
        #EXT-X-VERSION:3
        #EXT-X-TARGETDURATION:6
        #EXT-X-MEDIA-SEQUENCE:0
        #EXTINF:6.0,
        seg0.ts
        #EXTINF:6.0,
        seg1.ts
        #EXT-X-ENDLIST
    """.trimIndent()

    @Test
    fun `master variants parse with their bandwidths`() {
        val variants = HlsFilePlaylist.parseMasterVariants(master)
        assertEquals(3, variants.size)
        assertEquals(800_000L, variants[0].bandwidth)
        assertEquals("low.m3u8", variants[0].uri)
        assertEquals(5_000_000L, variants[2].bandwidth)
        assertEquals("high.m3u8", variants[2].uri)
    }

    @Test
    fun `highest bandwidth variant wins`() {
        assertEquals("high.m3u8", HlsFilePlaylist.pickHighestBandwidthVariant(master))
    }

    @Test
    fun `a media playlist has no variants`() {
        assertTrue(HlsFilePlaylist.parseMasterVariants(media).isEmpty())
        assertNull(HlsFilePlaylist.pickHighestBandwidthVariant(media))
    }

    @Test
    fun `a master playlist is a master and a media playlist is not`() {
        assertTrue(HlsFilePlaylist.isMaster(master))
        assertFalse(HlsFilePlaylist.isMaster(media))
    }

    @Test
    fun `endlist marks a playlist vod`() {
        assertTrue(HlsFilePlaylist.isVod(media))
    }

    @Test
    fun `playlist type vod marks a playlist vod without endlist`() {
        val text = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:6.0,\nseg0.ts\n"
        assertTrue(HlsFilePlaylist.isVod(text))
    }

    @Test
    fun `a live playlist is not vod`() {
        // No ENDLIST, no PLAYLIST-TYPE:VOD — the endless playlist a file download
        // must refuse, never chase.
        val live = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:42\n#EXTINF:6.0,\nseg42.ts\n"
        assertFalse(HlsFilePlaylist.isVod(live))
    }

    @Test
    fun `media segments parse with durations in order`() {
        val parsed = HlsFilePlaylist.parseMediaPlaylist(media)
        assertEquals(2, parsed.segments.size)
        assertEquals("seg0.ts", parsed.segments[0].uri)
        assertEquals(6.0, parsed.segments[0].durationSeconds, 0.001)
        assertEquals(1, parsed.segments[1].index)
        assertEquals(0, parsed.mediaSequence)
        assertTrue(parsed.isVod)
        assertNull(parsed.initSegmentUri)
    }

    @Test
    fun `media sequence is read`() {
        val text = "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:41\n#EXTINF:6.0,\nseg41.ts\n#EXT-X-ENDLIST\n"
        assertEquals(41, HlsFilePlaylist.parseMediaPlaylist(text).mediaSequence)
    }

    @Test
    fun `map init segment is read with its byte range`() {
        val text = """
            #EXTM3U
            #EXT-X-MAP:URI="init.mp4",BYTERANGE="720@0"
            #EXTINF:6.0,
            seg0.m4s
            #EXT-X-ENDLIST
        """.trimIndent()
        val parsed = HlsFilePlaylist.parseMediaPlaylist(text)
        assertEquals("init.mp4", parsed.initSegmentUri)
        assertEquals(720L, parsed.initByteRange?.length)
        assertEquals(0L, parsed.initByteRange?.offset)
    }

    @Test
    fun `explicit byte ranges parse with offsets`() {
        val text = """
            #EXTM3U
            #EXT-X-BYTERANGE:100@0
            #EXTINF:6.0,
            file.ts
            #EXT-X-BYTERANGE:100@200
            #EXTINF:6.0,
            file.ts
            #EXT-X-ENDLIST
        """.trimIndent()
        val parsed = HlsFilePlaylist.parseMediaPlaylist(text)
        assertEquals(100L, parsed.segments[0].byteRange?.length)
        assertEquals(0L, parsed.segments[0].byteRange?.offset)
        assertEquals(100L, parsed.segments[1].byteRange?.length)
        assertEquals(200L, parsed.segments[1].byteRange?.offset)
    }

    @Test
    fun `an offset-less byte range continues the previous sub-range of the same file`() {
        val text = """
            #EXTM3U
            #EXT-X-BYTERANGE:100@0
            #EXTINF:6.0,
            file.ts
            #EXT-X-BYTERANGE:100
            #EXTINF:6.0,
            file.ts
            #EXT-X-BYTERANGE:50
            #EXTINF:6.0,
            file.ts
            #EXT-X-ENDLIST
        """.trimIndent()
        val parsed = HlsFilePlaylist.parseMediaPlaylist(text)
        assertEquals(0L, parsed.segments[0].byteRange?.offset)
        assertEquals(100L, parsed.segments[1].byteRange?.offset)
        assertEquals(200L, parsed.segments[2].byteRange?.offset)
        assertEquals(50L, parsed.segments[2].byteRange?.length)
    }

    @Test
    fun `an offset-less first byte range starts at zero`() {
        val text = "#EXTM3U\n#EXT-X-BYTERANGE:100\n#EXTINF:6.0,\nfile.ts\n#EXT-X-ENDLIST\n"
        val parsed = HlsFilePlaylist.parseMediaPlaylist(text)
        assertEquals(0L, parsed.segments[0].byteRange?.offset)
    }

    @Test
    fun `key applies to the segments after it and none clears it`() {
        val text = """
            #EXTM3U
            #EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x00000000000000000000000000000001
            #EXTINF:6.0,
            seg0.ts
            #EXTINF:6.0,
            seg1.ts
            #EXT-X-KEY:METHOD=NONE
            #EXTINF:6.0,
            seg2.ts
            #EXT-X-ENDLIST
        """.trimIndent()
        val parsed = HlsFilePlaylist.parseMediaPlaylist(text)
        assertEquals("AES-128", parsed.segments[0].key?.method)
        assertEquals("key.bin", parsed.segments[0].key?.uri)
        assertEquals("0x00000000000000000000000000000001", parsed.segments[0].key?.ivHex)
        assertEquals("AES-128", parsed.segments[1].key?.method)
        assertNull(parsed.segments[2].key)
    }

    @Test
    fun `signature is stable for the same playlist and changes with it`() {
        val base = "https://example.invalid/play.m3u8"
        val first = HlsFilePlaylist.playlistSignature(base, media)
        assertEquals(first, HlsFilePlaylist.playlistSignature(base, media))
        assertEquals(64, first.length)
        // A re-minted playlist (different segment URLs) is a different signature —
        // the resume must not trust it.
        val changed = HlsFilePlaylist.playlistSignature(base, media.replace("seg0.ts", "seg0.ts?token=2"))
        assertFalse(first == changed)
        // The same text under another base URL is a different signature too.
        assertFalse(first == HlsFilePlaylist.playlistSignature("https://example.invalid/other.m3u8", media))
    }

    @Test
    fun `checkpoint round-trips and corrupt text decodes to null`() {
        val checkpoint = HlsFileCheckpoint("abcdef", 2, 1234L)
        assertEquals(checkpoint, HlsFileCheckpoint.decode(checkpoint.encode()))
        assertNull(HlsFileCheckpoint.decode(null))
        assertNull(HlsFileCheckpoint.decode(""))
        assertNull(HlsFileCheckpoint.decode("no-bars-here"))
        assertNull(HlsFileCheckpoint.decode("sig|-1|0"))
        assertNull(HlsFileCheckpoint.decode("sig|2|-5"))
    }
}
