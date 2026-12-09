package com.raddstream.app.data.downloads

import java.security.MessageDigest

/**
 * Pure HLS parsing for the HLS-to-file downloader (AirFlix pattern, §6 item 2):
 * follow the master playlist (max 3 levels), pick the highest-bandwidth variant, require
 * VOD, fetch segments sequentially, decrypt AES-128 in transit, honour #EXT-X-BYTERANGE.
 *
 * No networking and no Android here: parsing is pure so unit tests pin it; the transfer
 * loop in [HlsFileDownloader] does the fetching around these functions. General, not
 * host-specific: nothing here names a site, a hoster, or an upstream address — the only
 * address ever fetched is our own download redirector, rebuilt from the handle.
 */

/** One variant of a master playlist: its peak bandwidth and the URI of its media playlist. */
data class HlsFileVariant(val bandwidth: Long, val uri: String)

/** One `#EXT-X-BYTERANGE:n[@offset]` — a byte sub-range of the segment's file. */
data class HlsFileByteRange(val length: Long, val offset: Long?)

/**
 * One `#EXT-X-KEY` that applies to the segments after it. Only `AES-128` is supported
 * (anything else, incl. SAMPLE-AES, is refused by the downloader); `NONE` clears the key.
 * [ivHex] is the playlist's literal IV value (`0x…`) when present — null means "derive
 * from the media sequence", per RFC 8216 §4.3.2.2.
 */
data class HlsFileKey(val method: String, val uri: String?, val ivHex: String?)

/** One media segment: its URI, duration, byte-range, and the key in force for it. */
data class HlsFileSegment(
    val index: Int,
    val uri: String,
    val durationSeconds: Double,
    val byteRange: HlsFileByteRange?,
    val key: HlsFileKey?,
)

/**
 * A parsed media playlist. [isVod] is true only when the playlist carries `#EXT-X-ENDLIST`
 * or `#EXT-X-PLAYLIST-TYPE:VOD` — a live/event playlist is never downloadable as a file.
 * [initSegmentUri] is the `#EXT-X-MAP` URI when present: its bytes open the output, so
 * the file is a `.mp4`; without it the output is a `.ts` concatenation.
 */
data class HlsFileMediaPlaylist(
    val segments: List<HlsFileSegment>,
    val mediaSequence: Int,
    val initSegmentUri: String?,
    val initByteRange: HlsFileByteRange?,
    val isVod: Boolean,
)

/** Playlist / segment size caps, the AirFlix values: a manifest is text, a segment is media. */
internal const val HLS_FILE_PLAYLIST_MAX_BYTES: Long = 4L * 1024L * 1024L
internal const val HLS_FILE_SEGMENT_MAX_BYTES: Long = 64L * 1024L * 1024L

/** How many playlist levels the downloader follows (master → variant → variant). */
internal const val HLS_FILE_MAX_PLAYLIST_LEVELS: Int = 3

object HlsFilePlaylist {

    /** True for a master playlist (it points at variants, not media segments). */
    fun isMaster(text: String): Boolean =
        text.lineSequence().any { it.trim().startsWith("#EXT-X-STREAM-INF") }

    /**
     * True only for a finished (VOD) playlist: `#EXT-X-ENDLIST` or
     * `#EXT-X-PLAYLIST-TYPE:VOD`. A live/event playlist has neither, and downloading it
     * would chase an endless playlist — refused, never fetched.
     */
    fun isVod(text: String): Boolean {
        var vod = false
        for (raw in text.lineSequence()) {
            val line = raw.trim()
            when {
                line == "#EXT-X-ENDLIST" -> return true
                line.startsWith("#EXT-X-PLAYLIST-TYPE:") ->
                    if (line.substringAfter(':').trim().equals("VOD", ignoreCase = true)) vod = true
            }
        }
        return vod
    }

    /** Every variant of a master playlist, in playlist order. */
    fun parseMasterVariants(text: String): List<HlsFileVariant> {
        val lines = text.lines()
        val out = ArrayList<HlsFileVariant>()
        for (i in lines.indices) {
            val line = lines[i].trim()
            if (!line.startsWith("#EXT-X-STREAM-INF:")) continue
            val attrs = parseAttributes(line.substringAfter(':'))
            val bandwidth = attrs["BANDWIDTH"]?.toLongOrNull() ?: 0L
            val uri = lines.getOrNull(i + 1)?.trim().orEmpty()
            if (uri.isNotEmpty() && !uri.startsWith("#")) {
                out.add(HlsFileVariant(bandwidth, uri))
            }
        }
        return out
    }

    /** The highest-bandwidth variant's URI, or null when the playlist names none. */
    fun pickHighestBandwidthVariant(text: String): String? =
        parseMasterVariants(text).maxByOrNull { it.bandwidth }?.uri

    /**
     * Parse a media playlist: segments with their durations, byte-ranges and the key in
     * force for each, the `#EXT-X-MAP` init segment, the media sequence, and the VOD flag.
     * An `#EXT-X-BYTERANGE` without an offset continues where the previous sub-range of
     * the same file ended (RFC 8216 §4.3.2.2); a first offset-less range starts at 0.
     */
    fun parseMediaPlaylist(text: String): HlsFileMediaPlaylist {
        val segments = ArrayList<HlsFileSegment>()
        var mediaSequence = 0
        var initSegmentUri: String? = null
        var initByteRange: HlsFileByteRange? = null
        var vod = false
        var pendingDuration = 0.0
        var pendingByteRange: HlsFileByteRange? = null
        var currentKey: HlsFileKey? = null
        // Last sub-range end per file, for offset-less BYTERANGE continuation.
        val lastEndByUri = HashMap<String, Long>()
        var index = 0
        for (raw in text.lineSequence()) {
            val line = raw.trim()
            when {
                line.isEmpty() -> { /* skip blank */ }
                line == "#EXT-X-ENDLIST" -> vod = true
                line.startsWith("#EXT-X-PLAYLIST-TYPE:") ->
                    if (line.substringAfter(':').trim().equals("VOD", ignoreCase = true)) vod = true
                line.startsWith("#EXT-X-MEDIA-SEQUENCE:") ->
                    mediaSequence = line.substringAfter(':').trim().toIntOrNull() ?: 0
                line.startsWith("#EXT-X-MAP:") -> {
                    val attrs = parseAttributes(line.substringAfter(':'))
                    initSegmentUri = attrs["URI"]?.takeIf { it.isNotEmpty() }
                    initByteRange = attrs["BYTERANGE"]?.let { parseByteRange(it) }
                }
                line.startsWith("#EXT-X-KEY:") -> {
                    val attrs = parseAttributes(line.substringAfter(':'))
                    val method = attrs["METHOD"]?.trim().orEmpty()
                    currentKey = if (method.equals("NONE", ignoreCase = true)) {
                        null
                    } else {
                        HlsFileKey(method = method, uri = attrs["URI"], ivHex = attrs["IV"])
                    }
                }
                line.startsWith("#EXT-X-BYTERANGE:") -> {
                    pendingByteRange = parseByteRange(line.substringAfter(':'))
                }
                line.startsWith("#EXTINF:") -> {
                    pendingDuration = line.substringAfter(':').substringBefore(',').trim()
                        .toDoubleOrNull() ?: 0.0
                }
                line.startsWith("#") -> { /* other tags: not a segment */ }
                else -> {
                    // A segment URI. Resolve an offset-less byte-range against the
                    // previous sub-range of the same file; a first one starts at 0.
                    val range = pendingByteRange?.let { br ->
                        if (br.offset != null) br
                        else HlsFileByteRange(br.length, lastEndByUri[line] ?: 0L)
                    }
                    if (range != null) {
                        lastEndByUri[line] = range.offset!! + range.length
                    }
                    segments.add(
                        HlsFileSegment(
                            index = index,
                            uri = line,
                            durationSeconds = pendingDuration,
                            byteRange = range,
                            key = currentKey,
                        ),
                    )
                    index++
                    pendingDuration = 0.0
                    pendingByteRange = null
                }
            }
        }
        return HlsFileMediaPlaylist(
            segments = segments,
            mediaSequence = mediaSequence,
            initSegmentUri = initSegmentUri,
            initByteRange = initByteRange,
            isVod = vod,
        )
    }

    /**
     * The playlist signature (AirFlix pattern): SHA-256 of the base URL + the playlist text.
     * A resume is trusted only when the stored signature still matches — a re-minted
     * playlist (new segment URLs, new order) restarts from zero instead of appending
     * foreign bytes onto the old file.
     */
    fun playlistSignature(baseUrl: String, playlistText: String): String {
        val digest = MessageDigest.getInstance("SHA-256")
        digest.update(baseUrl.toByteArray(Charsets.UTF_8))
        digest.update(playlistText.toByteArray(Charsets.UTF_8))
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    /**
     * Parse an `#EXT-X-BYTERANGE:n[@offset]` value. A bare `n` keeps a null offset, and
     * the caller resolves it (the media parser continues the previous sub-range of the
     * same file; the init segment starts at 0).
     */
    internal fun parseByteRange(value: String): HlsFileByteRange? {
        val trimmed = value.trim()
        if (trimmed.isEmpty()) return null
        val parts = trimmed.split('@')
        val length = parts.getOrNull(0)?.toLongOrNull()?.takeIf { it > 0 } ?: return null
        val offset = parts.getOrNull(1)?.toLongOrNull()?.takeIf { it >= 0 }
        return HlsFileByteRange(length, offset)
    }

    /**
     * Parse a comma-separated `KEY=VALUE` attribute list where values may be quoted
     * (`URI="https://…"`, `IV=0x…`). Quotes are stripped; a bare value is kept as-is.
     */
    internal fun parseAttributes(value: String): Map<String, String> {
        val out = LinkedHashMap<String, String>()
        var i = 0
        while (i < value.length) {
            val eq = value.indexOf('=', i)
            if (eq < 0) break
            val key = value.substring(i, eq).trim()
            var j = eq + 1
            val parsed: String
            if (j < value.length && value[j] == '"') {
                val close = value.indexOf('"', j + 1)
                if (close < 0) break
                parsed = value.substring(j + 1, close)
                j = close + 1
            } else {
                val comma = value.indexOf(',', j)
                if (comma < 0) {
                    parsed = value.substring(j).trim()
                    j = value.length
                } else {
                    parsed = value.substring(j, comma).trim()
                    j = comma + 1
                }
            }
            if (key.isNotEmpty()) out[key] = parsed
            i = j
            while (i < value.length && (value[i] == ',' || value[i].isWhitespace())) i++
        }
        return out
    }
}
