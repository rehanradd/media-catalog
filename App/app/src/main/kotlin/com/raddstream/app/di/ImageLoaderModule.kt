package com.raddstream.app.di

import android.content.Context
import coil3.ImageLoader
import coil3.disk.DiskCache
import coil3.memory.MemoryCache
import coil3.request.CachePolicy
import com.raddstream.app.images.WsrvFallbackInterceptor
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.android.qualifiers.ApplicationContext
import dagger.hilt.components.SingletonComponent
import javax.inject.Singleton
import okio.Path.Companion.toPath

/**
 * Feel-instant S9 — Coil tuning: the image loader's caches, made explicit.
 *
 * Until the S9 slice the app ran Coil's defaults, which happened to be
 * close to the spec's numbers — memory 25% of the heap, disk 2% of storage
 * clamped to [10 MB, 250 MB] — but nothing pinned them, so a Coil upgrade
 * or a different device's storage size could quietly move either. The
 * numbers below are the same ones the spec asked for, now deliberate:
 *
 * - memory: 25% of the app's available memory ([IMAGE_MEMORY_CACHE_PERCENT]).
 * - disk: a flat 250 MB cap ([IMAGE_DISK_CACHE_MAX_BYTES]), not 2% of
 *   whatever storage the device happens to have free — a phone with a
 *   nearly-full 128 GB disk and one with a fresh 512 GB disk now keep the
 *   same poster budget.
 * - disk reads/writes are explicitly enabled ([CachePolicy.ENABLED]) — the
 *   default today, pinned so a request-level override somewhere cannot
 *   silently turn the disk cache off for the whole app.
 * - crossfade is on by default (speed audit S-7/P2-9, Dec 2026) — art fades
 *   in instead of popping over the shimmer. A request that sets its own
 *   crossfade still wins; this is the default for requests that never set one.
 *
 * The disk directory is Coil's own default (`image_cache` under the app
 * cache dir), named explicitly so the posters already on disk stay cached
 * across this change — a different directory would have wiped the cache
 * and re-fetched every poster on the next cold start.
 *
 * What this does NOT change, deliberately:
 * - The network client stays Coil's own default. The S1-warmed OkHttp
 *   cache belongs to the API client; the image disk cache is Coil's, and
 *   merging the two is a different slice's decision.
 * - Per-tile sizing stays where it already lives: [com.raddstream.app.images.PosterUrlPolicy]
 *   rewrites TMDB `/original/` to the smallest covering width, and
 *   [com.raddstream.app.ui.components.CatalogImage] + the S2 prefetch pass
 *   an explicit `.size(width, width)` on every request — the spec's
 *   "size() resolvers" already exist, verified, not re-added.
 * - Coil 3 (2026-11-23 library bump): the same tuning on coil3
 *   imports; network images now ride coil-network-okhttp (declared in
 *   the version catalog, auto-registered via service loader).
 *
 * What the wsrv slice adds (2026-11-20): the loader carries
 * [WsrvFallbackInterceptor] — poster loads go to the wsrv.nl resize
 * proxy first, and a failed proxy fetch retries once with the direct
 * URL. The interceptor is the whole fallback; nothing else in this
 * module knows about the proxy.
 */
@Module
@InstallIn(SingletonComponent::class)
object ImageLoaderModule {

    /** Memory cache: 25% of the app's available memory. */
    const val IMAGE_MEMORY_CACHE_PERCENT = 0.25

    /** Disk cache: a flat 250 MB cap, independent of free storage. */
    const val IMAGE_DISK_CACHE_MAX_BYTES = 250L * 1024 * 1024

    /** Coil's default disk-cache directory, named so it survives this change. */
    const val IMAGE_DISK_CACHE_DIR_NAME = "image_cache"

    @Provides
    @Singleton
    fun provideImageLoader(@ApplicationContext context: Context): ImageLoader =
        buildImageLoader(context)

    /**
     * The loader itself, as a plain function so a test can build one
     * without Hilt — the numbers it pins are the module's, and the test
     * should assert on them, not on the DI wiring alone.
     */
    fun buildImageLoader(context: Context): ImageLoader =
        ImageLoader.Builder(context)
            .memoryCache {
                MemoryCache.Builder()
                    .maxSizePercent(context, IMAGE_MEMORY_CACHE_PERCENT)
                    .build()
            }
            .diskCache {
                DiskCache.Builder()
                    .directory(context.cacheDir.resolve(IMAGE_DISK_CACHE_DIR_NAME).absolutePath.toPath())
                    .maxSizeBytes(IMAGE_DISK_CACHE_MAX_BYTES)
                    .build()
            }
            .diskCachePolicy(CachePolicy.ENABLED)
            // Speed audit S-7/P2-9 (Dec 2026): the loader crossfades by
            // default, so art fades in instead of popping over the
            // shimmer on a fast scroll. A request that sets its own
            // crossfade — [com.raddstream.app.ui.components.CatalogImage]
            // passes 200 ms, or 0 for reduced motion — still wins over
            // this default; this covers every other AsyncImage that
            // never sets one.
            .crossfade(true)
            .components { add(WsrvFallbackInterceptor()) }
            .build()
}
