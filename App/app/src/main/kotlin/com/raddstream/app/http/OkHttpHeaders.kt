package com.raddstream.app.http

import okhttp3.Request
import okhttp3.Response

/**
 * The OkHttp half of G1: the same per-item header rule as the Media3
 * wrapper ([HeaderAwareHttpDataSource]), for the paths that fetch with
 * OkHttp directly — the single-connection downloader, the segmented
 * downloader's probe + segment requests, the HLS ahead-buffer's playlist
 * + segment fetches, and the subtitle fetches.
 *
 * [Request.Builder.applyPerItemHeaders] sets each header (replacing any
 * same-named header already on the builder — a per-item `User-Agent`
 * wins over the brand one for that request only), then injects the
 * cookie session's cookies for the request URL when the map carries no
 * `Cookie` of its own. [CookieSessionStore.harvestFrom] feeds a
 * response's `Set-Cookie` back into the session; it never throws.
 */
fun Request.Builder.applyPerItemHeaders(
    headers: Map<String, String>,
    url: String,
    cookieSession: CookieSessionStore = CookieSessionStore.shared,
): Request.Builder {
    // G1: a loopback address is this device (the decrypting proxy), never
    // a hoster — no per-link header and no session cookie rides it.
    if (HttpHeaders.isLoopbackUrl(url)) return this
    val clean = HttpHeaders.sanitize(headers)
    for ((name, value) in clean) {
        header(name, value)
    }
    if (!HttpHeaders.hasCookie(clean)) {
        cookieSession.cookiesFor(url)?.let { header("Cookie", it) }
    }
    return this
}

/** Harvest `Set-Cookie` from an OkHttp response into the session. Never throws. */
fun CookieSessionStore.harvestFrom(url: String, response: Response) {
    runCatching {
        val setCookie = response.headers("Set-Cookie")
        if (setCookie.isNotEmpty()) storeFromSetCookie(url, setCookie)
    }
}
