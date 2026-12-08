package com.raddstream.app.player

import android.content.Context
import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.database.StandaloneDatabaseProvider
import androidx.media3.datasource.DataSink
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.cache.Cache
import androidx.media3.datasource.cache.CacheDataSink
import androidx.media3.datasource.cache.CacheDataSource
import androidx.media3.datasource.cache.LeastRecentlyUsedCacheEvictor
import androidx.media3.datasource.cache.SimpleCache
import java.io.File

/**
 * C-6 (8 Dec 2026): the persistent playback cache — streamed (non-kept)
 * video the player actually reuses.
 *
 * Until now the player read through [com.raddstream.app.data.cache.MediaDownloadCache]
 * only, and that factory is deliberately READ-ONLY: playback never wrote a
 * byte, so a re-watch, a seek back or a rung hop re-streamed from byte 0
 * and only explicitly kept titles benefited from on-disk bytes. This is the
 * second, separate cache for streamed playback only: a write-enabled
 * [CacheDataSource] over its own [SimpleCache], so the bytes the player
 * already fetched are served from disk next time.
 *
 * SEPARATE from the smart downloader on purpose, and never to be confused
 * with it:
 *  - Different directory (`cacheDir/playback_cache`, not
 *    `filesDir/media_downloads`), so the two [SimpleCache] folder locks
 *    never meet and a playback-cache wipe can never take a keep with it.
 *  - Different eviction: this one is LRU-bounded ([MAX_BYTES]), because
 *    streamed bytes are opportunistic — a user's keep must NEVER be
 *    evicted, which is why the download store keeps its NoOp evictor.
 *  - The player still reads the download store FIRST (see [PlaybackService]:
 *    this factory nests UNDER `MediaDownloadCache.playbackFactory`), so a
 *    completed HLS keep is served from the download store and never
 *    duplicated into this cache, and playback still never writes to the
 *    download store.
 *
 * The cache lives in [Context.getCacheDir]: it survives app restarts (a
 * re-watch tomorrow still hits), and the OS may reclaim it under storage
 * pressure — which is the right fate for opportunistic bytes. A plain
 * object (not a Hilt binding) because [PlaybackService] is a plain
 * MediaSessionService Hilt cannot reach — the same shape as
 * [com.raddstream.app.data.cache.MediaDownloadCache].
 */
@OptIn(UnstableApi::class)
object PlaybackCache {

    /** Directory under [Context.getCacheDir]; never the download store's name. */
    const val CACHE_DIR_NAME = "playback_cache"

    /**
     * 750 MB — inside the audit's 500 MB–1 GB band. Roughly a dozen
     * 1080p episodes' worth of segments at the bitrates this backend
     * serves: enough that a re-watch or a seek back hits, small enough
     * that it never competes with the 16 GB downloader ceiling.
     */
    const val MAX_BYTES: Long = 750L * 1024L * 1024L

    @Volatile
    private var cache: SimpleCache? = null

    /**
     * A write-enabled [CacheDataSource.Factory] over the playback cache,
     * for [upstream] (normally the player's HTTP factory). Cache hits
     * serve from disk, misses pass through to [upstream] and the bytes
     * are written into the cache on the way back — except streaming
     * manifests (see [isManifestUri]), which are never written.
     *
     * `FLAG_IGNORE_CACHE_ON_ERROR`: a corrupt cache entry falls back to
     * the network instead of failing playback — a cache must never be
     * the reason a title does not play.
     */
    fun cachingFactory(context: Context, upstream: DataSource.Factory): CacheDataSource.Factory {
        val cache = get(context.applicationContext)
        return CacheDataSource.Factory()
            .setCache(cache)
            .setUpstreamDataSourceFactory(upstream)
            .setCacheWriteDataSinkFactory(ManifestSkippingSinkFactory(cache))
            .setFlags(CacheDataSource.FLAG_IGNORE_CACHE_ON_ERROR)
    }

    /** The single cache for this process, created once from the application context. */
    fun get(context: Context): SimpleCache {
        cache?.let { return it }
        return synchronized(this) {
            cache ?: create(context.applicationContext).also { cache = it }
        }
    }

    private fun create(appContext: Context): SimpleCache {
        val cacheDir = File(appContext.cacheDir, CACHE_DIR_NAME)
        // Create the directory eagerly and synchronously: SimpleCache
        // builds it on a background init thread, so without this the
        // directory does not exist when get() returns — and any caller
        // that assumes "after get(), the cache lives in its own
        // directory" (the directory test, a wipe) would race the init
        // thread. That race failed once on main (a8e4c661, run
        // 48110974791) while the identical code passed on the branch
        // and on the next tip. mkdirs() on an existing directory is a
        // no-op, and SimpleCache's own init recreates the directory if
        // it is deleted later, so this changes nothing else.
        cacheDir.mkdirs()
        return SimpleCache(
            cacheDir,
            LeastRecentlyUsedCacheEvictor(MAX_BYTES),
            StandaloneDatabaseProvider(appContext),
        )
    }

    /**
     * Whether this URI is a streaming manifest (HLS playlist / DASH
     * manifest). Manifests are re-fetched every few seconds while a
     * stream plays, and a cached copy would be served stale: for live TV
     * the player would keep seeing the old playlist and stall at the live
     * edge, never learning about new segments. Media segments (`.ts`,
     * `.m4s`, progressive files) are the bytes worth keeping; manifests
     * are small and always re-fetched live.
     *
     * The check is on the URI path (never the query — a signed playlist
     * URL still ends in `.m3u8` before its `?token=`). The multivariant
     * playlist fetched through our own redirector address carries no
     * `.m3u8` and is fetched once per load, so caching that one response
     * is harmless: it is static for the load, and a fresh bundle mints a
     * fresh redirector URL, so it is never served to a later load.
     *
     * Residual gap, accepted: a media playlist served from an
     * extensionless host URL cannot be recognised here and would be
     * cached. Every host this backend serves uses `.m3u8`/`.mpd`
     * playlist URLs; if an extensionless live playlist ever appears, it
     * needs a content-type check at the HTTP layer instead.
     */
    fun isManifestUri(uri: Uri): Boolean {
        val path = uri.path ?: return false
        return path.endsWith(".m3u8", ignoreCase = true) ||
            path.endsWith(".mpd", ignoreCase = true)
    }

    /**
     * A [DataSink.Factory] that writes every response into the playback
     * cache EXCEPT streaming manifests ([isManifestUri]): a manifest open
     * gets a sink that swallows its bytes instead of a [CacheDataSink].
     * Reads are unaffected — a manifest simply never has a cached copy to
     * be served from, so it always reaches the network live.
     */
    private class ManifestSkippingSinkFactory(private val cache: Cache) : DataSink.Factory {
        override fun createDataSink(): DataSink = ManifestSkippingSink(cache)
    }

    private class ManifestSkippingSink(private val cache: Cache) : DataSink {
        private var delegate: CacheDataSink? = null

        override fun open(dataSpec: DataSpec) {
            delegate = if (isManifestUri(dataSpec.uri)) {
                null
            } else {
                CacheDataSink(cache, CacheDataSink.DEFAULT_FRAGMENT_SIZE)
                    .also { it.open(dataSpec) }
            }
        }

        override fun write(buffer: ByteArray, offset: Int, length: Int) {
            delegate?.write(buffer, offset, length)
        }

        override fun close() {
            delegate?.close()
            delegate = null
        }
    }
}
