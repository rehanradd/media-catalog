package com.raddstream.app.data.downloads

import com.raddstream.app.data.cache.HlsAheadBuffer
import com.raddstream.app.player.GATE_REFUSED_HTTP_STATUS
import java.io.IOException
import javax.crypto.Cipher
import javax.crypto.spec.IvParameterSpec
import javax.crypto.spec.SecretKeySpec
import kotlin.coroutines.coroutineContext
import kotlinx.coroutines.ensureActive

/**
 * HLS-to-file downloader (AirFlix pattern, §6 item 2): follow the master playlist (max
 * [HLS_FILE_MAX_PLAYLIST_LEVELS] levels), pick the highest-bandwidth variant, require VOD,
 * fetch segments sequentially, decrypt AES-128 in transit, concatenate into a `.mp4` (when
 * an `#EXT-X-MAP` init segment exists) or `.ts` file, honour `#EXT-X-BYTERANGE`, and resume
 * by playlist signature + segment index + file length.
 *
 * The transfer is explicit and separate from the keep engine: the mime gate that refuses
 * playlists as device files is deliberate, and this path is only ever started from the
 * viewer's own "Save as file" choice — never silently, never by routing.
 *
 * Headers: every playlist, segment, init and key fetch sends the per-stream headers from
 * [HlsFileHeadersProvider] — the seam for fix #1 (per-URL headers). The provider is fed
 * from `PlaybackInfo.httpHeaders`, the same source #1 wires; until #1 lands it answers
 * empty, and the fetches still go through our own redirector, which is the path that
 * works header-less today.
 */

/**
 * The header seam (fix #1): the per-stream headers for one fetch. Fed from
 * `PlaybackInfo.httpHeaders` — never invented here, never a hardcoded host, cookie, or
 * clearance value. A provider that answers empty is a download that sends User-Agent
 * only, exactly like the single-connection path today.
 */
fun interface HlsFileHeadersProvider {
    fun headersFor(url: String): Map<String, String>
}

/** One text fetch: the playlist text and the URL it actually came from (after redirects). */
data class HlsFileTextFetch(val text: String, val finalUrl: String, val code: Int)

/** One byte fetch: the bytes and the HTTP code (206 when a Range was honoured). */
data class HlsFileBytesFetch(val bytes: ByteArray, val code: Int)

/**
 * The network half of the transfer, so the engine is unit-tested with a fake fetcher and
 * the service supplies the real OkHttp one. Both calls must throw [IOException] (or a
 * subclass) on a transport failure, honour [kotlinx.coroutines.CancellationException],
 * and enforce the size caps ([HLS_FILE_PLAYLIST_MAX_BYTES] /
 * [HLS_FILE_SEGMENT_MAX_BYTES]) — a fetch over the cap throws [HlsFileLimitException].
 */
interface HlsFileFetcher {
    suspend fun fetchText(url: String, headers: Map<String, String>): HlsFileTextFetch
    suspend fun fetchBytes(url: String, headers: Map<String, String>, range: LongRange?): HlsFileBytesFetch
}

/** A fetch whose body ran past the playlist / segment cap. */
class HlsFileLimitException(message: String) : IOException(message)

/**
 * The file the transfer appends to. [length] is the bytes already on disk (the resume
 * proof); [append] writes at the end. The downloader never truncates or seeks — a
 * stale resume is reported as [HlsFileOutcome.StaleResume] and the caller restarts.
 */
interface HlsFileSink {
    fun length(): Long
    fun append(bytes: ByteArray)
}

/** The durable resume proof for one HLS-file download: signature + next segment + bytes. */
data class HlsFileCheckpoint(
    val signature: String,
    val nextSegmentIndex: Int,
    val downloadedBytes: Long,
) {
    fun encode(): String = "$signature|$nextSegmentIndex|$downloadedBytes"

    companion object {
        fun decode(raw: String?): HlsFileCheckpoint? {
            if (raw.isNullOrBlank()) return null
            return runCatching {
                val parts = raw.split('|')
                if (parts.size != 3) return null
                val signature = parts[0].takeIf { it.isNotBlank() } ?: return null
                val index = parts[1].toIntOrNull()?.takeIf { it >= 0 } ?: return null
                val bytes = parts[2].toLongOrNull()?.takeIf { it >= 0 } ?: return null
                HlsFileCheckpoint(signature, index, bytes)
            }.getOrNull()
        }
    }
}

/** One progress tick: segments done, bytes on disk, and the running total estimate. */
data class HlsFileProgress(
    val signature: String,
    val segmentsDone: Int,
    val totalSegments: Int,
    val nextSegmentIndex: Int,
    val bytesDownloaded: Long,
    /** Bytes-so-far × total segments ÷ segments done; null until the first segment lands. */
    val estimatedTotalBytes: Long?,
)

/** The container the transfer produced: `.mp4` when an init segment exists, else `.ts`. */
enum class HlsFileContainer { MP4, TS }

/** What one transfer did. */
sealed interface HlsFileOutcome {
    /** Every segment fetched and appended; the file is complete. */
    data class Complete(
        val bytesDownloaded: Long,
        val container: HlsFileContainer,
        val totalSegments: Int,
    ) : HlsFileOutcome

    /**
     * The stored checkpoint does not match this playlist (signature, segment range, or
     * file length) — the caller must restart from zero, never append onto the old file.
     */
    data object StaleResume : HlsFileOutcome

    /** Refused before any segment moved: live playlist, unsupported encryption, no segments. */
    data class Refused(val reason: String, val errorKind: String) : HlsFileOutcome

    /** Stopped mid-transfer: the checkpoint is the resume proof, the bytes stay on disk. */
    data class Failed(val reason: String, val errorKind: String) : HlsFileOutcome
}

class HlsFileDownloader(
    private val fetcher: HlsFileFetcher,
    private val headersProvider: HlsFileHeadersProvider,
) {

    /**
     * Run one transfer. [resume] is the stored checkpoint when this download already has
     * bytes on disk, null for a fresh start. Progress fires after the init segment and
     * after every segment, so the caller can persist the checkpoint and paint real
     * progress. Cancellation throws [kotlinx.coroutines.CancellationException] — the
     * checkpoint the last progress tick saved is what the next run resumes from.
     */
    suspend fun download(
        playlistUrl: String,
        sink: HlsFileSink,
        resume: HlsFileCheckpoint?,
        onProgress: (HlsFileProgress) -> Unit,
    ): HlsFileOutcome {
        val media = loadMediaPlaylist(playlistUrl)
        when (media) {
            is MediaLoad.Failed -> return HlsFileOutcome.Failed(media.reason, media.errorKind)
            is MediaLoad.Refused -> return HlsFileOutcome.Refused(media.reason, media.errorKind)
            is MediaLoad.Loaded -> {
                val playlist = media.playlist
                if (!playlist.isVod) {
                    return HlsFileOutcome.Refused(
                        "Only finished videos can be saved as a file — this stream is still live.",
                        DeviceDownloadErrorKind.NOT_VOD,
                    )
                }
                if (playlist.segments.isEmpty()) {
                    return HlsFileOutcome.Refused(
                        "This stream has no video in it.",
                        DeviceDownloadErrorKind.INCOMPLETE_FILE,
                    )
                }
                val signature = HlsFilePlaylist.playlistSignature(media.finalUrl, media.text)
                // Resume is trusted only when the signature matches, the segment index is
                // inside the playlist, and the file is exactly the checkpoint's length —
                // anything else restarts from zero (AirFlix's rule, made exact: a file
                // LONGER than the checkpoint is just as unproven as a shorter one).
                val startIndex: Int
                var downloaded: Long
                if (resume != null) {
                    if (resume.signature != signature ||
                        resume.nextSegmentIndex !in 0..playlist.segments.size ||
                        sink.length() != resume.downloadedBytes
                    ) {
                        return HlsFileOutcome.StaleResume
                    }
                    startIndex = resume.nextSegmentIndex
                    downloaded = resume.downloadedBytes
                } else {
                    if (sink.length() != 0L) return HlsFileOutcome.StaleResume
                    startIndex = 0
                    downloaded = 0L
                }
                val container =
                    if (playlist.initSegmentUri != null) HlsFileContainer.MP4 else HlsFileContainer.TS
                // The init segment opens a fresh file; a resume already holds it.
                if (downloaded == 0L && playlist.initSegmentUri != null) {
                    val initUrl = HlsAheadBuffer.resolveUrl(media.finalUrl, playlist.initSegmentUri)
                    val initRange = playlist.initByteRange?.let { br ->
                        val start = br.offset ?: 0L
                        start..(start + br.length - 1)
                    }
                    when (val init = fetchSegmentBytes(initUrl, initRange)) {
                        is SegmentBytes.Failed -> return HlsFileOutcome.Failed(init.reason, init.errorKind)
                        is SegmentBytes.Bytes -> {
                            sink.append(init.bytes)
                            downloaded += init.bytes.size
                            onProgress(
                                progress(signature, playlist, 0, downloaded),
                            )
                        }
                    }
                }
                val keyCache = HashMap<String, ByteArray>()
                for (segment in playlist.segments) {
                    coroutineContext.ensureActive()
                    if (segment.index < startIndex) continue
                    val segmentUrl = HlsAheadBuffer.resolveUrl(media.finalUrl, segment.uri)
                    val range = segment.byteRange?.let { br ->
                        val start = br.offset ?: 0L
                        start..(start + br.length - 1)
                    }
                    val raw = when (val fetched = fetchSegmentBytes(segmentUrl, range)) {
                        is SegmentBytes.Failed -> return HlsFileOutcome.Failed(fetched.reason, fetched.errorKind)
                        is SegmentBytes.Bytes -> fetched.bytes
                    }
                    val plain = when (val decrypted = decryptIfNeeded(segment, raw, media.finalUrl, playlist.mediaSequence, keyCache)) {
                        is SegmentBytes.Failed -> return HlsFileOutcome.Failed(decrypted.reason, decrypted.errorKind)
                        is SegmentBytes.Bytes -> decrypted.bytes
                    }
                    sink.append(plain)
                    downloaded += plain.size
                    onProgress(
                        progress(signature, playlist, segment.index + 1, downloaded),
                    )
                }
                return HlsFileOutcome.Complete(downloaded, container, playlist.segments.size)
            }
        }
    }

    private fun progress(
        signature: String,
        playlist: HlsFileMediaPlaylist,
        segmentsDone: Int,
        downloaded: Long,
    ): HlsFileProgress {
        val total = playlist.segments.size
        val estimated = if (segmentsDone > 0) downloaded * total / segmentsDone else null
        return HlsFileProgress(
            signature = signature,
            segmentsDone = segmentsDone,
            totalSegments = total,
            nextSegmentIndex = segmentsDone,
            bytesDownloaded = downloaded,
            estimatedTotalBytes = estimated,
        )
    }

    /** Fetch the media playlist, following master playlists up to the level cap. */
    private sealed interface MediaLoad {
        data class Loaded(val playlist: HlsFileMediaPlaylist, val finalUrl: String, val text: String) : MediaLoad
        data class Failed(val reason: String, val errorKind: String) : MediaLoad
        data class Refused(val reason: String, val errorKind: String) : MediaLoad
    }

    private suspend fun loadMediaPlaylist(url: String): MediaLoad {
        var currentUrl = url
        var level = 0
        while (true) {
            coroutineContext.ensureActive()
            val headers = headersProvider.headersFor(currentUrl)
            val fetched = try {
                fetcher.fetchText(currentUrl, headers)
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (limit: HlsFileLimitException) {
                return MediaLoad.Failed(
                    limit.message ?: "This stream's playlist is too large to save.",
                    DeviceDownloadErrorKind.TRANSFER_FAILED,
                )
            } catch (_: IOException) {
                return MediaLoad.Failed(
                    "The connection dropped while reading this stream.",
                    DeviceDownloadErrorKind.TRANSFER_FAILED,
                )
            }
            if (!httpOk(fetched.code)) {
                return MediaLoad.Failed(
                    "The server answered HTTP ${fetched.code} for this stream.",
                    hlsHttpErrorKind(fetched.code),
                )
            }
            if (!HlsFilePlaylist.isMaster(fetched.text)) {
                return MediaLoad.Loaded(
                    HlsFilePlaylist.parseMediaPlaylist(fetched.text),
                    fetched.finalUrl,
                    fetched.text,
                )
            }
            if (++level >= HLS_FILE_MAX_PLAYLIST_LEVELS) {
                return MediaLoad.Refused(
                    "This stream's playlist is nested too deep to save.",
                    DeviceDownloadErrorKind.TRANSFER_FAILED,
                )
            }
            val variant = HlsFilePlaylist.pickHighestBandwidthVariant(fetched.text)
                ?: return MediaLoad.Loaded(
                    HlsFilePlaylist.parseMediaPlaylist(fetched.text),
                    fetched.finalUrl,
                    fetched.text,
                )
            currentUrl = HlsAheadBuffer.resolveUrl(fetched.finalUrl, variant)
        }
    }

    private sealed interface SegmentBytes {
        data class Bytes(val bytes: ByteArray) : SegmentBytes
        data class Failed(val reason: String, val errorKind: String) : SegmentBytes
    }

    /** Fetch one segment (or init segment), honouring its byte-range when it has one. */
    private suspend fun fetchSegmentBytes(url: String, range: LongRange?): SegmentBytes {
        val headers = headersProvider.headersFor(url)
        val fetched = try {
            fetcher.fetchBytes(url, headers, range)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (limit: HlsFileLimitException) {
            return SegmentBytes.Failed(
                limit.message ?: "This stream's video is too large to save.",
                DeviceDownloadErrorKind.TRANSFER_FAILED,
            )
        } catch (_: IOException) {
            return SegmentBytes.Failed(
                "The connection dropped while saving this stream.",
                DeviceDownloadErrorKind.TRANSFER_FAILED,
            )
        }
        if (!httpOk(fetched.code)) {
            return SegmentBytes.Failed(
                "The server answered HTTP ${fetched.code} for this stream.",
                hlsHttpErrorKind(fetched.code),
            )
        }
        if (range != null && fetched.code != 206) {
            // A byte-range the server ignored returns the whole file, not the range —
            // slicing it would need the full file in memory, so refuse instead.
            return SegmentBytes.Failed(
                "The server would not serve part of this stream.",
                DeviceDownloadErrorKind.TRANSFER_FAILED,
            )
        }
        return SegmentBytes.Bytes(fetched.bytes)
    }

    /** Decrypt one segment in transit when its playlist carries an AES-128 key. */
    private suspend fun decryptIfNeeded(
        segment: HlsFileSegment,
        bytes: ByteArray,
        playlistUrl: String,
        mediaSequence: Int,
        keyCache: MutableMap<String, ByteArray>,
    ): SegmentBytes {
        val key = segment.key ?: return SegmentBytes.Bytes(bytes)
        if (!key.method.equals("AES-128", ignoreCase = true)) {
            return SegmentBytes.Failed(
                "This stream uses ${key.method} encryption, which cannot be saved as a file.",
                DeviceDownloadErrorKind.TRANSFER_FAILED,
            )
        }
        val keyUri = key.uri ?: return SegmentBytes.Failed(
            "This stream's encryption key has no address.",
            DeviceDownloadErrorKind.TRANSFER_FAILED,
        )
        val keyBytes = keyCache[keyUri] ?: run {
            val fetched = fetchKey(HlsAheadBuffer.resolveUrl(playlistUrl, keyUri))
            when (fetched) {
                is SegmentBytes.Failed -> return fetched
                is SegmentBytes.Bytes -> {
                    if (fetched.bytes.size != 16) {
                        return SegmentBytes.Failed(
                            "This stream's encryption key is not 16 bytes.",
                            DeviceDownloadErrorKind.TRANSFER_FAILED,
                        )
                    }
                    keyCache[keyUri] = fetched.bytes
                    fetched.bytes
                }
            }
        }
        // The IV is the playlist's own when it names one (a malformed one fails outright —
        // silently falling back to the sequence IV would decrypt with the wrong IV), else
        // the media-sequence-derived IV (RFC 8216 §4.3.2.2).
        val iv = if (key.ivHex != null) {
            parseIvHex(key.ivHex) ?: return SegmentBytes.Failed(
                "This stream's encryption IV is malformed.",
                DeviceDownloadErrorKind.TRANSFER_FAILED,
            )
        } else {
            sequenceIv(mediaSequence.toLong() + segment.index)
        }
        return try {
            SegmentBytes.Bytes(decryptAes128Cbc(keyBytes, iv, bytes))
        } catch (_: Exception) {
            SegmentBytes.Failed(
                "This stream's video could not be decrypted.",
                DeviceDownloadErrorKind.TRANSFER_FAILED,
            )
        }
    }

    /** Fetch one AES-128 key (16 bytes exactly), with the same per-stream headers. */
    private suspend fun fetchKey(url: String): SegmentBytes {
        val headers = headersProvider.headersFor(url)
        val fetched = try {
            fetcher.fetchBytes(url, headers, null)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: IOException) {
            return SegmentBytes.Failed(
                "The connection dropped while reading this stream's key.",
                DeviceDownloadErrorKind.TRANSFER_FAILED,
            )
        }
        if (!httpOk(fetched.code)) {
            return SegmentBytes.Failed(
                "The server answered HTTP ${fetched.code} for this stream's key.",
                hlsHttpErrorKind(fetched.code),
            )
        }
        return SegmentBytes.Bytes(fetched.bytes)
    }

    internal companion object {
        /** A 2xx answer is the only success — 3xx never reaches here (the fetcher follows). */
        internal fun httpOk(code: Int): Boolean = code in 200..299

        /** An HTTP code → its stable failure kind, the same mapping the single path uses. */
        internal fun hlsHttpErrorKind(code: Int): String = when (code) {
            404, 410 -> DeviceDownloadErrorKind.LINK_EXPIRED
            403, GATE_REFUSED_HTTP_STATUS -> DeviceDownloadErrorKind.HOST_REFUSED
            429 -> DeviceDownloadErrorKind.RATE_LIMITED
            else -> DeviceDownloadErrorKind.TRANSFER_FAILED
        }

        /** Parse a playlist IV (`0x…` hex) into 16 bytes; null when malformed. */
        internal fun parseIvHex(hex: String): ByteArray? {
            val clean = hex.trim().removePrefix("0x").removePrefix("0X")
            if (clean.length != 32) return null
            return runCatching {
                ByteArray(16) { i ->
                    clean.substring(i * 2, i * 2 + 2).toInt(16).toByte()
                }
            }.getOrNull()
        }

        /** A sequence number as a 16-byte big-endian IV (RFC 8216 §4.3.2.2). */
        internal fun sequenceIv(sequence: Long): ByteArray {
            val out = ByteArray(16)
            var value = sequence
            for (i in 15 downTo 8) {
                out[i] = (value and 0xFF).toByte()
                value = value ushr 8
            }
            return out
        }

        /** AES-128/CBC/PKCS5Padding decrypt — the only encryption a saved HLS file supports. */
        internal fun decryptAes128Cbc(key: ByteArray, iv: ByteArray, ciphertext: ByteArray): ByteArray {
            val cipher = Cipher.getInstance("AES/CBC/PKCS5Padding")
            cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), IvParameterSpec(iv))
            return cipher.doFinal(ciphertext)
        }
    }
}
