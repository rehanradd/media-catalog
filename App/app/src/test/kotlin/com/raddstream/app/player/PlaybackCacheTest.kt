package com.raddstream.app.player

import android.content.Context
import android.net.Uri
import androidx.media3.common.C
import androidx.media3.datasource.ByteArrayDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.test.core.app.ApplicationProvider
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.atomic.AtomicInteger
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * C-6 (8 Dec 2026): the persistent playback cache is a second, separate
 * cache from the smart downloader's 16 GB store — streamed bytes are
 * written here and reused, keeps are never touched, and live manifests
 * are never served stale.
 *
 * Runs on the JVM under Robolectric because the cache is a real
 * [androidx.media3.datasource.cache.SimpleCache] (SQLite index, folder
 * lock) — the round-trip tests below prove the wiring, not just the
 * constants: a segment read twice reaches the upstream once, a manifest
 * read twice reaches it both times.
 *
 * The cache is a process singleton, so every round-trip test uses its
 * own URI — a URI cached by an earlier test in the same fork would
 * make the upstream-open count lie.
 */
@RunWith(RobolectricTestRunner::class)
class PlaybackCacheTest {

    private val context: Context
        get() = ApplicationProvider.getApplicationContext()

    @Test
    fun `cache size sits inside the audit band of 500 MB to 1 GB`() {
        assertTrue(
            "playback cache must be at least 500 MB, was ${PlaybackCache.MAX_BYTES}",
            PlaybackCache.MAX_BYTES >= 500L * 1024L * 1024L,
        )
        assertTrue(
            "playback cache must be at most 1 GB, was ${PlaybackCache.MAX_BYTES}",
            PlaybackCache.MAX_BYTES <= 1024L * 1024L * 1024L,
        )
    }

    @Test
    fun `playback cache directory is not the download store`() {
        assertNotEquals(
            "a playback-cache wipe must never be able to take a user keep with it",
            "media_downloads",
            PlaybackCache.CACHE_DIR_NAME,
        )
        PlaybackCache.get(context)
        assertTrue(
            "the playback cache must live in its own directory",
            File(context.cacheDir, PlaybackCache.CACHE_DIR_NAME).exists(),
        )
    }

    @Test
    fun `manifest URIs are recognised and media URIs are not`() {
        assertTrue(PlaybackCache.isManifestUri(Uri.parse("https://cdn.example.test/hls/playlist.m3u8")))
        assertTrue(PlaybackCache.isManifestUri(Uri.parse("https://cdn.example.test/hls/playlist.m3u8?token=abc123")))
        assertTrue(PlaybackCache.isManifestUri(Uri.parse("https://cdn.example.test/dash/manifest.mpd")))
        assertTrue(PlaybackCache.isManifestUri(Uri.parse("https://cdn.example.test/dash/manifest.MPD?x=1")))
        assertFalse(PlaybackCache.isManifestUri(Uri.parse("https://cdn.example.test/hls/seg-0001.ts")))
        assertFalse(PlaybackCache.isManifestUri(Uri.parse("https://cdn.example.test/hls/seg-0001.m4s?token=abc123")))
        assertFalse(PlaybackCache.isManifestUri(Uri.parse("https://cdn.example.test/video.mp4")))
        assertFalse(
            "the redirector address that carries the multivariant playlist has no manifest suffix",
            PlaybackCache.isManifestUri(Uri.parse("https://raddstream.duckdns.org/api/v1/stream?id=abc123")),
        )
        assertFalse(PlaybackCache.isManifestUri(Uri.parse("https://cdn.example.test/hls/")))
    }

    @Test
    fun `a segment read twice hits the network once`() {
        val bytes = "segment-bytes".toByteArray()
        val opens = AtomicInteger(0)
        val factory = PlaybackCache.cachingFactory(context, CountingUpstream(bytes, opens))
        val uri = Uri.parse("https://cdn.example.test/roundtrip/seg-0001.ts")

        assertArrayEquals(bytes, readFully(factory.createDataSource(), uri))
        assertArrayEquals(bytes, readFully(factory.createDataSource(), uri))

        assertEquals(
            "the second read of the same segment must be served from the playback cache",
            1,
            opens.get(),
        )
    }

    @Test
    fun `a manifest read twice hits the network twice`() {
        val bytes = "#EXTM3U\n#EXT-X-VERSION:3\n".toByteArray()
        val opens = AtomicInteger(0)
        val factory = PlaybackCache.cachingFactory(context, CountingUpstream(bytes, opens))
        val uri = Uri.parse("https://cdn.example.test/roundtrip-live/playlist.m3u8")

        assertArrayEquals(bytes, readFully(factory.createDataSource(), uri))
        assertArrayEquals(bytes, readFully(factory.createDataSource(), uri))

        assertEquals(
            "a live playlist must never be served from the cache — the second read re-fetches it",
            2,
            opens.get(),
        )
    }

    private fun readFully(source: DataSource, uri: Uri): ByteArray {
        val out = ByteArrayOutputStream()
        val buffer = ByteArray(1024)
        source.open(DataSpec(uri))
        try {
            while (true) {
                val read = source.read(buffer, 0, buffer.size)
                if (read == C.RESULT_END_OF_INPUT) break
                if (read > 0) out.write(buffer, 0, read)
            }
        } finally {
            source.close()
        }
        return out.toByteArray()
    }

    /** An upstream that answers every URI with the same bytes and counts its opens. */
    private class CountingUpstream(
        private val bytes: ByteArray,
        private val opens: AtomicInteger,
    ) : DataSource.Factory {
        override fun createDataSource(): DataSource {
            val inner = ByteArrayDataSource(bytes)
            return object : DataSource by inner {
                override fun open(dataSpec: DataSpec): Long {
                    opens.incrementAndGet()
                    return inner.open(dataSpec)
                }
            }
        }
    }
}
