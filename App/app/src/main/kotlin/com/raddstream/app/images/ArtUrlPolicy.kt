package com.raddstream.app.images

import java.net.URI

/**
 * Phase 7 (M4): which image URLs the app may fetch directly.
 *
 * The catalog's art already travels through the server: `redact.public_art_value`
 * wraps any non-public-CDN poster/backdrop into `/api/v1/art?id=<signed>&k=…`, so
 * a catalog row never hands Coil a scraper's upstream address in the first place.
 * This policy is the client-side second lock on the same door — the one place art
 * loads ([CatalogImage]) refuses any URL that is not our own server, a public
 * image CDN, or a neutral upload host, and paints the fallback card instead.
 *
 * Fail OPEN while the configured server host is still loading (`serverHost == null`):
 * the server already vets catalog art, so the loading window only skips this
 * defense-in-depth check — it never invents an address, and a null host is a
 * loading state, not a reason to blank every poster on first launch.
 *
 * A relative URL is never allowed: the server always sends absolute art URLs on
 * real requests, so a relative one is a row the server did not vet.
 */
object ArtUrlPolicy {

    /**
     * The public image CDNs the server's art proxy passes through untouched
     * (`redact.PUBLIC_IMAGE_HOSTS`) — mirrors, not inventions; a host leaves
     * this list only when the server's list does.
     */
    val PUBLIC_IMAGE_HOSTS: Set<String> = setOf(
        "image.tmdb.org",
        "image.themoviedb.org",
        "www.themoviedb.org",
        "m.media-amazon.com",
        "assets-in.bmscdn.com",
        "i.ytimg.com",
        "encrypted-tbn0.gstatic.com",
        "occ-0-5264-3647.1.nflxso.net",
        "resizing.flixster.com",
    )

    /** Neutral upload hosts the catalog legitimately points art at. */
    val NEUTRAL_UPLOAD_HOSTS: Set<String> = setOf(
        "i.imgur.com",
        "iili.io",
        "imgurworld.top",
        "catimages.org",
        "i.imageflix.cam",
    )

    private const val GOOGLE_USER_CONTENT_SUFFIX = ".googleusercontent.com"

    /**
     * The public image proxy poster loads route through
     * ([PosterUrlPolicy.wsrvFor]): a free resize proxy, not a catalog
     * source. It is NOT in [PUBLIC_IMAGE_HOSTS] — that list mirrors the
     * server's `redact.PUBLIC_IMAGE_HOSTS`, and the server never sees a
     * wsrv.nl URL (it only ever serves TMDB URLs or its own `/api/v1/art`
     * handles). The proxy only ever fetches the public CDN or neutral
     * upload URL the app would otherwise fetch directly, so it learns
     * nothing new — and the app never builds a wsrv URL from a signed art
     * handle or a scraper upstream address. A lookalike host
     * (wsrv.nl.evil.com) is still refused: this is an exact-host match,
     * like the rest.
     */
    val IMAGE_PROXY_HOSTS: Set<String> = setOf("wsrv.nl")

    /**
     * Bundled Home seed art (Nov 2026): the poster/backdrop files shipped
     * inside the APK for the first-open Home (`bundled_home.json` +
     * `bundled_posters/` in assets). The prefix is pinned to that one
     * directory on purpose — a `file:` URL anywhere else is still refused
     * below, so a row can never smuggle a local path past this policy.
     * `..` segments are refused too: an asset URI is an address the app
     * itself authored, and a traversal in one is not an address at all.
     */
    const val BUNDLED_ASSET_PREFIX = "file:///android_asset/bundled_posters/"

    /** True when [url] names a bundled seed image inside this APK. */
    fun isBundledAsset(url: String?): Boolean {
        val clean = url?.trim() ?: return false
        return clean.startsWith(BUNDLED_ASSET_PREFIX) && ".." !in clean
    }

    /** True when Coil may fetch [url]: our server, a public CDN, or a neutral upload host. */
    fun isAllowed(url: String?, serverHost: String?): Boolean {
        if (url.isNullOrBlank()) return false
        // Bundled art is not a fetch at all: the bytes are already on the
        // device, inside this APK, so no host is ever contacted and the
        // scheme/host checks below do not apply to it.
        if (isBundledAsset(url)) return true
        if (serverHost == null) return true
        val uri = runCatching { URI(url.trim()) }.getOrNull() ?: return false
        val scheme = uri.scheme?.lowercase() ?: return false
        if (scheme != "http" && scheme != "https") return false
        val host = uri.host?.lowercase()?.trimEnd('.') ?: return false
        if (host == serverHost.lowercase().trimEnd('.')) return true
        if (host in PUBLIC_IMAGE_HOSTS) return true
        if (host in IMAGE_PROXY_HOSTS) return true
        if (host in NEUTRAL_UPLOAD_HOSTS) return true
        if (host == "googleusercontent.com" || host.endsWith(GOOGLE_USER_CONTENT_SUFFIX)) return true
        return false
    }

    /** The host of a configured server URL (`https://raddstream.duckdns.org` → that host), or null. */
    fun hostOf(serverUrl: String?): String? {
        if (serverUrl.isNullOrBlank()) return null
        return runCatching { URI(serverUrl.trim()).host?.lowercase()?.trimEnd('.') }.getOrNull()
    }
}
