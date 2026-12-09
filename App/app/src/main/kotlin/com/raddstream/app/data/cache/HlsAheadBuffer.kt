package com.raddstream.app.data.cache

import com.raddstream.app.http.CookieSessionStore
import com.raddstream.app.http.UrlHeaderRegistry
import com.raddstream.app.http.applyPerItemHeaders
import com.raddstream.app.http.harvestFrom
import com.raddstream.app.player.GATE_REFUSED_HTTP_STATUS
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.io.IOException
import kotlin.coroutines.coroutineContext

/**
 * Segment-level ahead-of-playback buffer for `hls_manifest` sources (`cat_links.kind =
 * 'hls_manifest'`). Downloads media segments ahead of the playhead, then emits a local `.m3u8`
 * that Media3 can open: covered segments resolve to files already on disk, uncovered ones still
 * resolve to their remote URL so a hybrid online/offline playback works while we catch up.
 *
 * Mirrors [AheadFetcher]'s guarantees at the segment grain: never re-download a segment we
 * already hold (a covered segment is simply left in place and marked), an ephemeral manifest
 * that dies keeps every downloaded segment and asks to re-resolve, and every file lives in the
 * app's private directory (app-only playback).
 */
class HlsAheadBuffer(
    private val client: OkHttpClient,
    private val clock: UptimeClock,
) {

    data class Result(
        val segments: List<HlsSegment>,
        val coveredIndices: Set<Int>,
        val localPlaylist: File?,
        val sourceDead: Boolean,
        val error: String?,
        /**
         * Salaar (2026-11-12): our redirector refused the manifest with the quality
         * gate's 402 — the rung cannot play for this viewer, and no retry or
         * re-resolve will change that. Distinct from [sourceDead]: a gated rung is
         * not a rotted URL. A 402 on a *segment* is upstream's, not ours, and
         * stays a plain failure — only the manifest fetch can be the gate.
         */
        val gated: Boolean = false,
    ) {
        val isComplete: Boolean get() = segments.isNotEmpty() && coveredIndices.size == segments.size
    }

    /**
     * @param workDir private directory holding this resource's segments + `local.m3u8`.
     * @param startSegmentIndex playhead segment; we buffer from here forward.
     * @param aheadSegments how many segments to keep ahead of the playhead.
     * @param headers G1 (9 Dec 2026): the per-URL headers the server served
     *   for this link — sent with the playlist fetch and with every segment
     *   fetch (segments resolve against the playlist host, so the
     *   manifest's headers are the segment's headers too). Empty means
     *   "look the manifest URL up in the in-memory header registry" (the
     *   keep/preview seed registered them there); a URL with nothing
     *   registered fetches exactly as before.
     */
    suspend fun run(
        manifestUrl: String,
        workDir: File,
        startSegmentIndex: Int,
        aheadSegments: Int,
        headers: Map<String, String> = emptyMap(),
    ): Result = withContext(Dispatchers.IO) {
        if (!workDir.exists()) workDir.mkdirs()
        val manifestHeaders = headers.ifEmpty { UrlHeaderRegistry.shared.resolve(manifestUrl) }
        val loaded = loadMediaPlaylist(manifestUrl, manifestHeaders)
        if (loaded.gated) {
            return@withContext Result(
                emptyList(), emptySet(), null,
                sourceDead = false, error = "manifest_gated", gated = true,
            )
        }
        val media = loaded.playlist
            ?: return@withContext Result(emptyList(), emptySet(), null, sourceDead = true, error = "manifest_unreachable")
        val mediaText = media.text

        val segments = HlsPlaylist.parseSegments(mediaText)
        if (segments.isEmpty()) {
            return@withContext Result(emptyList(), emptySet(), null, sourceDead = false, error = "no_segments")
        }

        val covered = HashSet<Int>()
        var lastError: String? = null
        // Overflow-safe: a full-download pass asks for Int.MAX_VALUE ahead, so the
        // addition must not wrap. The window is the rest of the playlist either way.
        val upper = minOf(
            segments.size - 1,
            (startSegmentIndex.toLong() + aheadSegments)
                .coerceAtMost((segments.size - 1).toLong()).toInt(),
        )
        for (i in startSegmentIndex..upper) {
            coroutineContext.ensureActive()
            val seg = segments[i]
            val localFile = File(workDir, "seg_${seg.index}.bin")
            if (localFile.exists() && localFile.length() > 0) {
                covered.add(seg.index) // already have it — never re-fetch
                continue
            }
            // Segments resolve against the playlist they came from, not the address we
            // asked for: our redirector 302s, and a relative segment ref belongs to the
            // final playlist URL, never to /api/v1/stream.
            val url = resolveUrl(media.finalUrl, seg.uri)
            when (val outcome = downloadSegment(url, localFile, manifestHeaders)) {
                SegmentOutcome.Saved -> covered.add(seg.index)
                SegmentOutcome.Dead -> {
                    lastError = "segment_404"
                    break
                }
                SegmentOutcome.Failed -> {
                    lastError = "segment_io"
                    break
                }
                SegmentOutcome.Cancelled -> throw kotlinx.coroutines.CancellationException("cancelled")
            }
        }

        val playlistFile = File(workDir, "local.m3u8")
        val text = HlsPlaylist.rewriteLocal(
            segments = segments,
            coveredIndices = covered,
            localSegmentPath = { s -> File(workDir, "seg_${s.index}.bin").absolutePath },
            originalHeaderText = headerOf(mediaText),
        )
        playlistFile.writeText(text)
        Result(
            segments = segments,
            coveredIndices = covered,
            localPlaylist = playlistFile,
            sourceDead = lastError == "segment_404",
            error = lastError,
        )
    }

    private enum class SegmentOutcome { Saved, Dead, Failed, Cancelled }

    private suspend fun downloadSegment(
        url: String,
        dest: File,
        headers: Map<String, String> = emptyMap(),
    ): SegmentOutcome {
        val tmp = File(dest.absolutePath + ".part")
        val request = Request.Builder().url(url)
            .applyPerItemHeaders(headers, url)
            .build()
        var response: okhttp3.Response? = null
        try {
            response = client.newCall(request).execute()
            CookieSessionStore.shared.harvestFrom(url, response)
            if (response.code == 403 || response.code == 404 || response.code == 410) {
                return SegmentOutcome.Dead
            }
            if (!response.isSuccessful) return SegmentOutcome.Failed
            val input = response.body?.byteStream() ?: return SegmentOutcome.Failed
            tmp.outputStream().use { out ->
                val buf = ByteArray(RangeByteFetcher.CHUNK_BYTES)
                while (true) {
                    coroutineContext.ensureActive()
                    val n = input.read(buf)
                    if (n == -1) break
                    out.write(buf, 0, n)
                }
            }
            return if (tmp.renameTo(dest)) SegmentOutcome.Saved else SegmentOutcome.Failed
        } catch (ce: kotlinx.coroutines.CancellationException) {
            throw ce
        } catch (io: IOException) {
            return SegmentOutcome.Failed
        } finally {
            try {
                response?.close()
            } catch (_: IOException) {
            }
            if (tmp.exists() && !dest.exists()) tmp.delete()
        }
    }

    /** Fetch a media playlist; if the URL is a master, descend to the highest-bandwidth variant. */
    private suspend fun loadMediaPlaylist(url: String, headers: Map<String, String> = emptyMap()): ManifestLoad {
        val first = fetchText(url, headers)
        if (first.gated) return ManifestLoad(null, gated = true)
        val firstPlaylist = first.playlist ?: return ManifestLoad(null, gated = false)
        if (!HlsPlaylist.isMaster(firstPlaylist.text)) return ManifestLoad(firstPlaylist, gated = false)
        val variant = pickVariantUrl(firstPlaylist.text, firstPlaylist.finalUrl)
            ?: return ManifestLoad(firstPlaylist, gated = false)
        // The variant is a second playlist of the same link: it carries
        // the same per-URL headers as the master.
        val second = fetchText(variant, headers)
        if (second.gated) return ManifestLoad(null, gated = true)
        return ManifestLoad(second.playlist ?: firstPlaylist, gated = false)
    }

    /** A media playlist plus whether our redirector refused it with the gate's 402. */
    private data class ManifestLoad(val playlist: FetchedPlaylist?, val gated: Boolean)

    /** One text fetch: the playlist when the fetch succeeded, and whether it was gate-refused. */
    private data class TextFetch(val playlist: FetchedPlaylist?, val gated: Boolean)

    private suspend fun fetchText(url: String, headers: Map<String, String> = emptyMap()): TextFetch {
        val request = Request.Builder().url(url)
            .applyPerItemHeaders(headers, url)
            .build()
        var response: okhttp3.Response? = null
        return try {
            response = client.newCall(request).execute()
            CookieSessionStore.shared.harvestFrom(url, response)
            if (response.isSuccessful) {
                val body = response.body?.string() ?: return TextFetch(null, gated = false)
                // The URL the bytes actually came from: after our redirector's 302 this
                // is the playlist host, and relative segment refs resolve against it.
                TextFetch(FetchedPlaylist(body, response.request.url.toString()), gated = false)
            } else {
                // A 402 that arrived without a redirect is OUR gate refusing the
                // rung; a 402 after a redirect is upstream's, and stays a plain
                // unreachable manifest.
                TextFetch(
                    null,
                    gated = response.code == GATE_REFUSED_HTTP_STATUS &&
                        response.request.url.toString() == url,
                )
            }
        } catch (_: IOException) {
            TextFetch(null, gated = false)
        } finally {
            try {
                response?.close()
            } catch (_: IOException) {
            }
        }
    }

    private fun pickVariantUrl(master: String, masterUrl: String): String? {
        val lines = master.lines()
        var last: String? = null
        for (i in lines.indices) {
            if (lines[i].trim().startsWith("#EXT-X-STREAM-INF")) {
                val next = lines.getOrNull(i + 1)?.trim().orEmpty()
                if (next.isNotEmpty() && !next.startsWith("#")) last = next
            }
        }
        return last?.let { resolveUrl(masterUrl, it) }
    }

    /** A fetched playlist plus the URL it actually came from (after redirects). */
    private data class FetchedPlaylist(val text: String, val finalUrl: String)

    /** Keep the leading tag block of the original media playlist (EXTM3U + session tags). */
    private fun headerOf(text: String): String =
        text.lineSequence().takeWhile { it.startsWith("#") }.joinToString("\n").ifBlank { "#EXTM3U" }

    companion object {
        /**
         * Resolve a possibly-relative segment/variant URI against the manifest URL. Prefers
         * [java.net.URI] resolution (handles absolute-path and relative references correctly
         * against the full manifest URL), and falls back to a manual join if the manifest URL
         * is itself not a strict URI.
         */
        fun resolveUrl(manifestUrl: String, ref: String): String {
            if (ref.startsWith("http://") || ref.startsWith("https://")) return ref
            return try {
                java.net.URI(manifestUrl).resolve(ref).toString()
            } catch (_: Exception) {
                val dir = manifestUrl.substringBeforeLast('/', "")
                if (ref.startsWith("/")) {
                    val schemeHost = manifestUrl.substringBefore("//").ifEmpty { "https:" } +
                        "//" + manifestUrl.substringAfter("//").substringBefore("/")
                    "$schemeHost$ref"
                } else {
                    "$dir/$ref"
                }
            }
        }
    }
}
