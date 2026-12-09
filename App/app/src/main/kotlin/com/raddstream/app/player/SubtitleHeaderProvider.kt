package com.raddstream.app.player

/**
 * G7 — the headers a subtitle fetch sends.
 *
 * The bundle subtitle fetch is plain OkHttp with no headers, so a
 * header-gated subtitle host fails where the video itself plays. Subtitle
 * fetches must send the same per-stream headers fix #1 wires from
 * [PlaybackInfo.httpHeaders] — and from nowhere else: this provider is a
 * seam, not a source. It never invents headers, never holds a host list,
 * never holds a secret.
 *
 * SEAM (9 Dec 2026): fix/per-url-headers-cookie-session (#1) has now
 * merged, so the default below is live — it reads the active rendition's
 * [PlaybackInfo.httpHeaders] directly, the same source #1 uses, and the
 * fetch applies them via #1's `applyPerItemHeaders`. If #1 ever lands a
 * different header source (for example a per-URL cookie session keyed by
 * the fetch URL), the parent connects it with exactly one line at the
 * PlayerViewModel wiring site:
 *
 *     subtitleHeaderProvider = <the provider #1 built>
 *
 * …and deletes this default. The provider takes the subtitle URL so a
 * URL-keyed source can answer per fetch; the default ignores it because
 * the rendition's headers are per-stream, not per-URL.
 */
fun interface SubtitleHeaderProvider {
    fun headersFor(subtitleUrl: String): Map<String, String>
}
