package com.raddstream.app.data.downloads

import java.io.ByteArrayOutputStream
import java.io.IOException
import javax.crypto.Cipher
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The HLS-to-file transfer (9 Dec 2026, AirFlix pattern), pinned with a fake fetcher —
 * no network, no Android: playlist following, VOD refusal, AES-128 decryption,
 * byte-ranges, and the playlist-signature resume. The two required proofs live here:
 * a resume continues from the next segment (never zero), and a non-VOD playlist is
 * refused before any segment moves.
 */
class HlsFileDownloaderTest {

    private val playlistUrl = "https://example.invalid/media.m3u8"
    private val headers = mapOf("Referer" to "https://example.invalid/")

    private fun mediaPlaylist(vararg segments: String, vod: Boolean = true): String {
        val sb = StringBuilder("#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:0\n")
        for (seg in segments) {
            sb.append("#EXTINF:6.0,\n").append(seg).append('\n')
        }
        if (vod) sb.append("#EXT-X-ENDLIST\n")
        return sb.toString()
    }

    /** An in-memory fetcher: fixed texts/bytes, recorded requests, injectable failures. */
    private class FakeHlsFetcher(
        private val texts: Map<String, HlsFileTextFetch> = emptyMap(),
        private val bytes: Map<String, ByteArray> = emptyMap(),
        private val failBytesOn: Set<String> = emptySet(),
        private val rangeCode: Int = 206,
    ) : HlsFileFetcher {
        val textRequests = mutableListOf<String>()
        val byteRequests = mutableListOf<Pair<String, LongRange?>>()
        val requestHeaders = mutableListOf<Map<String, String>>()
        override suspend fun fetchText(url: String, headers: Map<String, String>): HlsFileTextFetch {
            textRequests += url
            requestHeaders += headers
            return texts[url] ?: HlsFileTextFetch("", url, 404)
        }

        override suspend fun fetchBytes(
            url: String,
            headers: Map<String, String>,
            range: LongRange?,
        ): HlsFileBytesFetch {
            byteRequests += url to range
            requestHeaders += headers
            if (url in failBytesOn) throw IOException("boom")
            val body = bytes[url] ?: return HlsFileBytesFetch(ByteArray(0), 404)
            if (range == null) return HlsFileBytesFetch(body, 200)
            val start = range.first.coerceAtLeast(0L).toInt()
            val end = minOf(range.last.toInt(), body.size - 1)
            if (start > end) return HlsFileBytesFetch(ByteArray(0), 416)
            return HlsFileBytesFetch(body.copyOfRange(start, end + 1), rangeCode)
        }
    }

    private class MemorySink(initial: ByteArray = ByteArray(0)) : HlsFileSink {
        private val out = ByteArrayOutputStream().also { it.write(initial) }
        override fun length(): Long = out.size().toLong()
        override fun append(bytes: ByteArray) {
            out.write(bytes)
        }

        fun bytes(): ByteArray = out.toByteArray()
    }

    private fun downloader(fetcher: HlsFileFetcher) =
        HlsFileDownloader(fetcher, HlsFileHeadersProvider { headers })

    private fun encryptAes128(key: ByteArray, iv: ByteArray, plain: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/CBC/PKCS5Padding")
        cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), IvParameterSpec(iv))
        return cipher.doFinal(plain)
    }

    @Test
    fun `a plain playlist downloads every segment in order as ts`() = runBlocking {
        val playlist = mediaPlaylist("seg0.ts", "seg1.ts", "seg2.ts")
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = mapOf(
                "https://example.invalid/seg0.ts" to "AAAA".toByteArray(),
                "https://example.invalid/seg1.ts" to "BBBB".toByteArray(),
                "https://example.invalid/seg2.ts" to "CCCC".toByteArray(),
            ),
        )
        val sink = MemorySink()
        val progress = mutableListOf<HlsFileProgress>()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) { progress += it }
        val complete = outcome as HlsFileOutcome.Complete
        assertEquals(12L, complete.bytesDownloaded)
        assertEquals(HlsFileContainer.TS, complete.container)
        assertEquals(3, complete.totalSegments)
        assertEquals("AAAABBBBCCCC", sink.bytes().toString(Charsets.UTF_8))
        // The last progress tick names the whole file: 3 of 3 segments, 12 bytes.
        assertEquals(3, progress.last().segmentsDone)
        assertEquals(3, progress.last().totalSegments)
        assertEquals(12L, progress.last().bytesDownloaded)
        assertEquals(12L, progress.last().estimatedTotalBytes)
        // Every fetch — playlist and segments — carried the per-stream headers.
        assertTrue(fetcher.requestHeaders.isNotEmpty())
        assertTrue(fetcher.requestHeaders.all { it["Referer"] == "https://example.invalid/" })
    }

    @Test
    fun `resume by signature continues from the next segment, never from zero`() = runBlocking {
        val playlist = mediaPlaylist("seg0.ts", "seg1.ts", "seg2.ts")
        val segmentBytes = mapOf(
            "https://example.invalid/seg0.ts" to "AAAA".toByteArray(),
            "https://example.invalid/seg1.ts" to "BBBB".toByteArray(),
            "https://example.invalid/seg2.ts" to "CCCC".toByteArray(),
        )
        // Run 1: the transfer dies on the last segment.
        val firstFetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = segmentBytes,
            failBytesOn = setOf("https://example.invalid/seg2.ts"),
        )
        val sink = MemorySink()
        val progress = mutableListOf<HlsFileProgress>()
        val first = downloader(firstFetcher).download(playlistUrl, sink, null) { progress += it }
        assertTrue(first is HlsFileOutcome.Failed)
        assertEquals("AAAABBBB", sink.bytes().toString(Charsets.UTF_8))
        // The checkpoint the last progress tick saved: signature + next segment (2) + 8 bytes.
        val checkpoint = HlsFileCheckpoint(
            progress.last().signature,
            progress.last().nextSegmentIndex,
            progress.last().bytesDownloaded,
        )
        assertEquals(2, checkpoint.nextSegmentIndex)
        assertEquals(8L, checkpoint.downloadedBytes)
        // Run 2: a healthy network, the same sink, the stored checkpoint.
        val secondFetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = segmentBytes,
        )
        val resumedProgress = mutableListOf<HlsFileProgress>()
        val second = downloader(secondFetcher).download(playlistUrl, sink, checkpoint) { resumedProgress += it }
        val complete = second as HlsFileOutcome.Complete
        assertEquals(12L, complete.bytesDownloaded)
        assertEquals("AAAABBBBCCCC", sink.bytes().toString(Charsets.UTF_8))
        // The proof: the second run fetched ONLY the missing segment — never seg0/seg1.
        assertEquals(
            listOf("https://example.invalid/seg2.ts" to null),
            secondFetcher.byteRequests,
        )
        assertEquals(1, resumedProgress.size)
        assertEquals(3, resumedProgress.single().segmentsDone)
    }

    @Test
    fun `a non-vod playlist is refused before any segment moves`() = runBlocking {
        val live = mediaPlaylist("seg0.ts", "seg1.ts", vod = false)
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(live, playlistUrl, 200)),
            bytes = mapOf("https://example.invalid/seg0.ts" to "AAAA".toByteArray()),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        val refused = outcome as HlsFileOutcome.Refused
        assertEquals(DeviceDownloadErrorKind.NOT_VOD, refused.errorKind)
        assertEquals(0, sink.bytes().size)
        assertTrue(fetcher.byteRequests.isEmpty())
    }

    @Test
    fun `a playlist type vod without endlist is accepted`() = runBlocking {
        val text = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:6.0,\nseg0.ts\n"
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(text, playlistUrl, 200)),
            bytes = mapOf("https://example.invalid/seg0.ts" to "AAAA".toByteArray()),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        assertTrue(outcome is HlsFileOutcome.Complete)
        assertEquals("AAAA", sink.bytes().toString(Charsets.UTF_8))
    }

    @Test
    fun `a changed playlist signature restarts instead of appending`() = runBlocking {
        val playlist = mediaPlaylist("seg0.ts", "seg1.ts")
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = mapOf("https://example.invalid/seg0.ts" to "AAAA".toByteArray()),
        )
        val sink = MemorySink("AAAA".toByteArray())
        // A checkpoint for a DIFFERENT playlist (another signature): untrusted.
        val stale = HlsFileCheckpoint("deadbeef", 1, 4L)
        val outcome = downloader(fetcher).download(playlistUrl, sink, stale) {}
        assertEquals(HlsFileOutcome.StaleResume, outcome)
        assertTrue(fetcher.byteRequests.isEmpty())
        // A checkpoint whose byte count disagrees with the file is just as stale.
        val signature = HlsFilePlaylist.playlistSignature(playlistUrl, playlist)
        val wrongLength = HlsFileCheckpoint(signature, 1, 999L)
        assertEquals(
            HlsFileOutcome.StaleResume,
            downloader(fetcher).download(playlistUrl, sink, wrongLength) {},
        )
    }

    @Test
    fun `a master playlist follows the highest bandwidth variant`() = runBlocking {
        val master = """
            #EXTM3U
            #EXT-X-STREAM-INF:BANDWIDTH=800000
            low.m3u8
            #EXT-X-STREAM-INF:BANDWIDTH=2400000
            mid.m3u8
            #EXT-X-STREAM-INF:BANDWIDTH=5000000
            high.m3u8
        """.trimIndent()
        val highMedia = mediaPlaylist("seg0.ts")
        val fetcher = FakeHlsFetcher(
            texts = mapOf(
                playlistUrl to HlsFileTextFetch(master, playlistUrl, 200),
                "https://example.invalid/high.m3u8" to HlsFileTextFetch(highMedia, "https://example.invalid/high.m3u8", 200),
                "https://example.invalid/mid.m3u8" to HlsFileTextFetch(mediaPlaylist("other.ts"), "https://example.invalid/mid.m3u8", 200),
            ),
            bytes = mapOf("https://example.invalid/seg0.ts" to "AAAA".toByteArray()),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        assertTrue(outcome is HlsFileOutcome.Complete)
        assertEquals(listOf(playlistUrl, "https://example.invalid/high.m3u8"), fetcher.textRequests)
        assertEquals("AAAA", sink.bytes().toString(Charsets.UTF_8))
    }

    @Test
    fun `aes-128 segments decrypt in transit with the playlist iv`() = runBlocking {
        val key = "0123456789abcdef".toByteArray()
        val iv = ByteArray(16).also { it[15] = 1 }
        val playlist = """
            #EXTM3U
            #EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x00000000000000000000000000000001
            #EXTINF:6.0,
            seg0.ts
            #EXTINF:6.0,
            seg1.ts
            #EXT-X-ENDLIST
        """.trimIndent()
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = mapOf(
                "https://example.invalid/key.bin" to key,
                "https://example.invalid/seg0.ts" to encryptAes128(key, iv, "AAAA".toByteArray()),
                "https://example.invalid/seg1.ts" to encryptAes128(key, iv, "BBBB".toByteArray()),
            ),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        assertTrue(outcome is HlsFileOutcome.Complete)
        assertEquals("AAAABBBB", sink.bytes().toString(Charsets.UTF_8))
        // The key was fetched once, with the same per-stream headers.
        assertEquals(1, fetcher.byteRequests.count { it.first == "https://example.invalid/key.bin" })
    }

    @Test
    fun `a key without iv derives it from the media sequence`() = runBlocking {
        val key = "0123456789abcdef".toByteArray()
        // Media sequence 7: segment 0 uses IV 7, segment 1 uses IV 8.
        val playlist = """
            #EXTM3U
            #EXT-X-MEDIA-SEQUENCE:7
            #EXT-X-KEY:METHOD=AES-128,URI="key.bin"
            #EXTINF:6.0,
            seg0.ts
            #EXTINF:6.0,
            seg1.ts
            #EXT-X-ENDLIST
        """.trimIndent()
        val iv7 = ByteArray(16).also { it[15] = 7 }
        val iv8 = ByteArray(16).also { it[15] = 8 }
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = mapOf(
                "https://example.invalid/key.bin" to key,
                "https://example.invalid/seg0.ts" to encryptAes128(key, iv7, "AAAA".toByteArray()),
                "https://example.invalid/seg1.ts" to encryptAes128(key, iv8, "BBBB".toByteArray()),
            ),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        assertTrue(outcome is HlsFileOutcome.Complete)
        assertEquals("AAAABBBB", sink.bytes().toString(Charsets.UTF_8))
    }

    @Test
    fun `an unsupported key method fails instead of saving ciphertext`() = runBlocking {
        val playlist = """
            #EXTM3U
            #EXT-X-KEY:METHOD=SAMPLE-AES,URI="key.bin"
            #EXTINF:6.0,
            seg0.ts
            #EXT-X-ENDLIST
        """.trimIndent()
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = mapOf("https://example.invalid/seg0.ts" to "AAAA".toByteArray()),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        assertTrue(outcome is HlsFileOutcome.Failed)
        assertEquals(0, sink.bytes().size)
    }

    @Test
    fun `byte ranges are honoured with range requests`() = runBlocking {
        val fileBytes = ByteArray(100) { it.toByte() }
        val playlist = """
            #EXTM3U
            #EXT-X-BYTERANGE:10@0
            #EXTINF:6.0,
            file.bin
            #EXT-X-BYTERANGE:10
            #EXTINF:6.0,
            file.bin
            #EXT-X-BYTERANGE:10@30
            #EXTINF:6.0,
            file.bin
            #EXT-X-ENDLIST
        """.trimIndent()
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = mapOf("https://example.invalid/file.bin" to fileBytes),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        assertTrue(outcome is HlsFileOutcome.Complete)
        assertEquals(
            listOf(0L..9L, 10L..19L, 30L..39L),
            fetcher.byteRequests.map { it.second },
        )
        val expected = fileBytes.copyOfRange(0, 10) + fileBytes.copyOfRange(10, 20) + fileBytes.copyOfRange(30, 40)
        assertTrue(expected.contentEquals(sink.bytes()))
    }

    @Test
    fun `a ranged fetch answered 200 fails instead of slicing a whole file`() = runBlocking {
        val playlist = """
            #EXTM3U
            #EXT-X-BYTERANGE:10@0
            #EXTINF:6.0,
            file.bin
            #EXT-X-ENDLIST
        """.trimIndent()
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = mapOf("https://example.invalid/file.bin" to ByteArray(100) { it.toByte() }),
            rangeCode = 200,
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        assertTrue(outcome is HlsFileOutcome.Failed)
        assertEquals(0, sink.bytes().size)
    }

    @Test
    fun `an init segment opens the file as mp4`() = runBlocking {
        val playlist = """
            #EXTM3U
            #EXT-X-MAP:URI="init.mp4"
            #EXTINF:6.0,
            seg0.m4s
            #EXT-X-ENDLIST
        """.trimIndent()
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = mapOf(
                "https://example.invalid/init.mp4" to "INIT".toByteArray(),
                "https://example.invalid/seg0.m4s" to "AAAA".toByteArray(),
            ),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        val complete = outcome as HlsFileOutcome.Complete
        assertEquals(HlsFileContainer.MP4, complete.container)
        assertEquals("INITAAAA", sink.bytes().toString(Charsets.UTF_8))
    }

    @Test
    fun `a missing segment fails as link expired`() = runBlocking {
        val playlist = mediaPlaylist("seg0.ts", "seg1.ts")
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch(playlist, playlistUrl, 200)),
            bytes = mapOf("https://example.invalid/seg0.ts" to "AAAA".toByteArray()),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        val failed = outcome as HlsFileOutcome.Failed
        assertEquals(DeviceDownloadErrorKind.LINK_EXPIRED, failed.errorKind)
        // The first segment stays on disk: the resume proof for the next run.
        assertEquals("AAAA", sink.bytes().toString(Charsets.UTF_8))
    }

    @Test
    fun `a missing playlist fails as link expired`() = runBlocking {
        val fetcher = FakeHlsFetcher(texts = emptyMap())
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        val failed = outcome as HlsFileOutcome.Failed
        assertEquals(DeviceDownloadErrorKind.LINK_EXPIRED, failed.errorKind)
    }

    @Test
    fun `an empty playlist is refused`() = runBlocking {
        val fetcher = FakeHlsFetcher(
            texts = mapOf(playlistUrl to HlsFileTextFetch("#EXTM3U\n#EXT-X-ENDLIST\n", playlistUrl, 200)),
        )
        val sink = MemorySink()
        val outcome = downloader(fetcher).download(playlistUrl, sink, null) {}
        assertTrue(outcome is HlsFileOutcome.Refused)
    }

    // ── TS container sniff (DownloadService companion, pure) ───────────────

    @Test
    fun `ts head needs the sync byte at the packet starts`() {
        val good = ByteArray(376) { 0 }
        good[0] = 0x47
        good[188] = 0x47
        assertTrue(DownloadService.containerHeadLooksLikeTs(good))
        val noSecondSync = ByteArray(376) { 0 }
        noSecondSync[0] = 0x47
        assertFalse(DownloadService.containerHeadLooksLikeTs(noSecondSync))
        val short = byteArrayOf(0x47)
        assertTrue(DownloadService.containerHeadLooksLikeTs(short))
        assertFalse(DownloadService.containerHeadLooksLikeTs(byteArrayOf(0x00)))
        assertFalse(DownloadService.containerHeadLooksLikeTs(ByteArray(0)))
    }
}
