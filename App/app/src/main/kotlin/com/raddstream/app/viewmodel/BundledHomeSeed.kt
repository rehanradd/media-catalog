package com.raddstream.app.viewmodel

import android.content.Context
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject

/**
 * Bundled Home seed (Nov 2026): the first-open Home, shipped inside the APK.
 *
 * The user's 27 Nov direction, half built until now: the app already showed a
 * code-drawn welcome placeholder while posters loaded ([WelcomePoster]) and
 * warmed server art after the first load ([PosterPrefetch]) — but before the
 * first API answer Home was skeletons. The seed closes that half: real
 * catalog rows (curated from the live catalog at build time, with real
 * poster/backdrop art saved as webp in assets) render instantly on a fresh
 * install, and the live load behind them replaces each rail with the
 * server's rows as it answers — the seed is a first-open bridge, never a
 * fact.
 *
 * The payload is the same JSON shape as the disk cache ([CachedHomePayload]),
 * decoded through the same [decodeHomeCache] path, so a missing or malformed
 * bundled file degrades to nothing exactly like a corrupt disk cache. The
 * rows are restored with [restoreSeedSections], which marks them seeded so
 * [cachedSectionsOf] never writes them to the disk cache as if the server
 * had answered, and a successful load clears the flag when live rows land.
 * A seeded tile taps through to Detail by its real work id exactly like a
 * live row — the seed carries no stand-in identity.
 */
object BundledHomeSeed {

    /** The asset holding the seed payload (`App/app/src/main/assets/`). */
    const val ASSET_PATH = "bundled_home.json"

    /**
     * The seed payload, or null when there is none to show. [readJson] is
     * the asset read itself, injected so a test can hand over a string
     * without Android: a missing file, an empty file, or a payload that
     * fails to decode are all the same answer — no seed, skeletons as
     * before. Nothing here throws.
     */
    internal fun load(readJson: () -> String?): CachedHomePayload? {
        val json = runCatching { readJson() }.getOrNull()?.takeIf { it.isNotBlank() }
            ?: return null
        return decodeHomeCache(json)
    }
}

/** The asset read behind [BundledHomeSeed.load], as Hilt provides it. */
class BundledHomeSeedSource @Inject constructor(
    @ApplicationContext private val context: Context,
) {
    /** The bundled seed JSON, or null when the APK carries none (or it fails to read). */
    fun readJson(): String? = runCatching {
        context.assets.open(BundledHomeSeed.ASSET_PATH).bufferedReader().use { it.readText() }
    }.getOrNull()
}
