package com.raddstream.app.http

/**
 * Per-URL HTTP headers (G1 — the AirFlix #1 fix): the small, general
 * helpers every request path shares, so the player, the HLS keep manager,
 * the segment fetcher and the downloaders all send exactly the headers the
 * server served for a link — and nothing the server did not serve.
 *
 * Nothing here names a host, a site, a secret or a value. Headers arrive
 * from the server per link ([com.raddstream.app.player.PlaybackInfo.httpHeaders]
 * and its siblings) and are applied verbatim, after sanitising. A header
 * the server never sent is never invented here.
 *
 * Pure Kotlin (no Android, no OkHttp, no Media3) so a unit test pins it
 * without a device.
 */
object HttpHeaders {

    /**
     * Headers a per-link map must never carry onto a request, even when the
     * server sent them: hop-by-hop framing the transport owns, and `Host`,
     * which names the wrong machine after our redirector's 302. Dropped,
     * never rewritten — a request with a stale Host is worse than one
     * without it.
     */
    private val FORBIDDEN_NAMES = setOf(
        "host",
        "content-length",
        "connection",
        "transfer-encoding",
        "keep-alive",
        "upgrade",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        // G1: the resume Range is owned by the downloader / Media3's
        // DataSpec, never by a per-link map — a server-sent Range would
        // clobber the resume offset (or a seek) on the request that
        // carries it.
        "range",
    )

    /**
     * The headers that may actually go out: trimmed, blank names and blank
     * values dropped, forbidden names dropped. Case is preserved as sent —
     * HTTP names are case-insensitive on the wire and the server's casing
     * is the readable one.
     */
    fun sanitize(headers: Map<String, String>): Map<String, String> {
        if (headers.isEmpty()) return emptyMap()
        val out = LinkedHashMap<String, String>(headers.size)
        for ((name, value) in headers) {
            val cleanName = name.trim()
            val cleanValue = value.trim()
            if (cleanName.isEmpty() || cleanValue.isEmpty()) continue
            if (cleanName.lowercase() in FORBIDDEN_NAMES) continue
            out[cleanName] = cleanValue
        }
        return out
    }

    /**
     * Merge layers left to right; a later layer wins. Keys compare
     * case-insensitively (a later `referer` replaces an earlier `Referer`),
     * and the winning entry keeps the later layer's casing.
     */
    fun merge(vararg layers: Map<String, String>): Map<String, String> {
        if (layers.isEmpty()) return emptyMap()
        val out = LinkedHashMap<String, String>()
        val seenLower = HashMap<String, String>()
        for (layer in layers) {
            for ((name, value) in sanitize(layer)) {
                val lower = name.lowercase()
                val previous = seenLower[lower]
                if (previous != null) out.remove(previous)
                seenLower[lower] = name
                out[name] = value
            }
        }
        return out
    }

    /** True when [headers] already carries a Cookie (any casing). */
    fun hasCookie(headers: Map<String, String>): Boolean =
        headers.keys.any { it.equals("Cookie", ignoreCase = true) }

    /** True when the address is this device (loopback): no per-link header ever rides it. */
    fun isLoopbackUrl(url: String): Boolean {
        val host = runCatching { java.net.URI(url).host }.getOrNull()?.lowercase().orEmpty()
        // A bare "127." prefix is NOT enough: "127.0.0.1.evil.example" is a
        // DNS name that merely starts with those digits, not this device.
        // Only a full 127/8 quad (or localhost / ::1) counts as loopback.
        return host == "localhost" || host == "[::1]" || host == "::1" ||
            host.matches(Regex("127\\.\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}"))
    }

    // ── Minimal JSON codec for a string map ──────────────────────────────
    //
    // One flat object, nothing else — the shape a Room column and a
    // SharedPreferences ledger can both hold. Hand-rolled instead of Gson
    // so this package stays dependency-free and the codec is pinned by
    // its own test; a malformed value decodes to empty, never throws.

    /** Encode as `{"Referer":"https://…","Origin":"https://…"}`; empty → `{}`. */
    fun toJson(headers: Map<String, String>): String {
        if (headers.isEmpty()) return "{}"
        val sb = StringBuilder("{")
        var first = true
        for ((name, value) in sanitize(headers)) {
            if (!first) sb.append(',')
            first = false
            sb.append('"').append(escapeJson(name)).append("\":\"")
                .append(escapeJson(value)).append('"')
        }
        return sb.append('}').toString()
    }

    /** Decode what [toJson] wrote; anything malformed is empty, never a throw. */
    fun fromJson(json: String?): Map<String, String> {
        if (json.isNullOrBlank()) return emptyMap()
        val text = json.trim()
        if (!text.startsWith("{") || !text.endsWith("}")) return emptyMap()
        val body = text.substring(1, text.length - 1).trim()
        if (body.isEmpty()) return emptyMap()
        val out = LinkedHashMap<String, String>()
        var i = 0
        while (i < body.length) {
            val key = readJsonString(body, i) ?: return emptyMap()
            i = key.second
            i = skipWs(body, i)
            if (i >= body.length || body[i] != ':') return emptyMap()
            i = skipWs(body, i + 1)
            val value = readJsonString(body, i) ?: return emptyMap()
            i = value.second
            out[key.first] = value.first
            i = skipWs(body, i)
            if (i < body.length && body[i] == ',') {
                i = skipWs(body, i + 1)
                if (i >= body.length) return emptyMap()
            } else if (i < body.length) {
                return emptyMap()
            }
        }
        return out
    }

    private fun escapeJson(s: String): String {
        val sb = StringBuilder(s.length)
        for (c in s) {
            when (c) {
                '"' -> sb.append("\\\"")
                '\\' -> sb.append("\\\\")
                '\n' -> sb.append("\\n")
                '\r' -> sb.append("\\r")
                '\t' -> sb.append("\\t")
                else -> if (c < ' ') sb.append("\\u%04x".format(c.code)) else sb.append(c)
            }
        }
        return sb.toString()
    }

    private fun skipWs(s: String, from: Int): Int {
        var i = from
        while (i < s.length && s[i].isWhitespace()) i++
        return i
    }

    /** Read `"..."` at [from]; null when it is not a string. Returns value + next index. */
    private fun readJsonString(s: String, from: Int): Pair<String, Int>? {
        var i = skipWs(s, from)
        if (i >= s.length || s[i] != '"') return null
        i++
        val sb = StringBuilder()
        while (i < s.length) {
            val c = s[i]
            when {
                c == '"' -> return sb.toString() to (i + 1)
                c == '\\' -> {
                    if (i + 1 >= s.length) return null
                    when (val e = s[i + 1]) {
                        '"' -> sb.append('"')
                        '\\' -> sb.append('\\')
                        '/' -> sb.append('/')
                        'n' -> sb.append('\n')
                        'r' -> sb.append('\r')
                        't' -> sb.append('\t')
                        'b' -> sb.append('\b')
                        'f' -> sb.append('\u000C')
                        'u' -> {
                            if (i + 5 >= s.length) return null
                            val code = s.substring(i + 2, i + 6).toIntOrNull(16) ?: return null
                            sb.append(code.toChar())
                            i += 4
                        }
                        else -> return null
                    }
                    i += 2
                }
                c < ' ' -> return null
                else -> {
                    sb.append(c)
                    i++
                }
            }
        }
        return null
    }
}
