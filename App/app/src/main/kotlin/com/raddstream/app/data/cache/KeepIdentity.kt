package com.raddstream.app.data.cache

import java.net.URLDecoder

/**
 * The identity glue between an opaque redirector handle and the engine's byte-ledger key.
 *
 * WHY THIS EXISTS: [SourceIdentity] is the right primitive for a stable, URL-rotation-proof
 * identity, but its [SourceIdentity.key] is a pipe-joined string that the engine ALSO uses as an
 * on-disk file name (see [StorageGate.openForWrite]). A handle is base64-ish noise that can
 * contain `/`, which would corrupt that path. [SourceIdentity.digestHex] is explicitly the
 * filesystem-safe fold of that same key, so we key every keep task by the digest and keep the
 * exact handle in the task's `resourceId` column for the resolver to read back. Same identity,
 * safe name, no second state machine.
 *
 * There is deliberately nothing here that could hold a site, a hoster, or an upstream address:
 * the only address ever produced is our own redirector, rebuilt from the handle by
 * [com.raddstream.app.network.streamRedirectUrl].
 */
object KeepIdentity {

    /**
     * A fixed link-kind token used ONLY inside the identity key, so a keep's [sourceKeyFor] is
     * identical whether it was tapped on the detail screen or adopted by the player, regardless of
     * whether the eventual file turns out to be HLS or progressive. The task's own `linkKind`
     * column still records the real kind for the engine's fetch branch.
     */
    const val BOUNDARY_KIND = "media"

    /** releaseId is folded to a constant: the opaque handle is the whole identity of a keep. */
    const val KEEP_RELEASE_ID = 0L

    private const val STREAM_ROUTE = "/api/v1/stream"

    /**
     * The engine's join key + on-disk file name for an opaque handle. Deterministic across
     * restarts and across every URL rotation, because it folds only the handle.
     */
    fun sourceKeyFor(handle: String): String {
        val clean = handle.trim()
        val identity = SourceIdentity.from(
            releaseId = KEEP_RELEASE_ID,
            linkKind = BOUNDARY_KIND,
            // Any stable URL works here: with a non-blank resourceId the key never consults the
            // path, so the redirector address is supplied only to satisfy the API shape.
            url = STREAM_ROUTE,
            resourceId = clean,
            expectedSizeBytes = null,
        )
        return identity.digestHex()
    }

    /**
     * Recover the opaque handle from OUR OWN redirector address (`.../api/v1/stream?id=<handle>`),
     * url-decoded back to the exact string the server issued. Returns null for any address that is
     * not our stream route, so a non-redirector URL can never seed a keep.
     */
    fun handleFromRedirectorUrl(url: String?): String? {
        val trimmed = url?.trim()?.takeIf { it.isNotEmpty() } ?: return null
        if (!trimmed.contains(STREAM_ROUTE)) return null
        val query = trimmed.substringAfter('?', "")
        if (query.isEmpty()) return null
        for (pair in query.split('&')) {
            val key = pair.substringBefore('=').trim()
            if (key != "id") continue
            val raw = pair.substringAfter('=', "")
            val decoded = runCatching { URLDecoder.decode(raw, "UTF-8") }.getOrNull() ?: return null
            return decoded.takeIf { it.isNotBlank() }
        }
        return null
    }

    /**
     * Map a resolved descriptor onto the engine's fetch branches. Only the exact HLS
     * [CacheCoordinator.KIND_HLS] value routes to the segment buffer, and only the exact DASH
     * [CacheCoordinator.KIND_DASH] value routes to the Media3 DASH downloader; everything else is
     * treated as a progressive byte-range file. Unknown or absent types are progressive, the safe
     * default.
     *
     * 3 Dec 2026 (inventory 1-20): a mime alone cannot decide this. The redirector can answer a
     * file link with an mpegurl mime — the Doraemon 720p tap resolved to a playlist link whose
     * mime said mpegurl while the only real copy was a single file — and routing that to the
     * keep engine stores HLS segments the player cannot open as a local file, while the
     * device-file path's container/length gates never run. So a descriptor that names a single
     * file — a file kind, or a file-sized file_size_bytes — stays progressive even when the mime
     * says mpegurl. EngineHls is only for a genuine playlist: kind "playlist", an mpegurl mime
     * with no file signal, or a .m3u8 URL. When the descriptor contradicts itself (a playlist
     * kind with a file-sized total), the device-file path wins: it has the completion gates,
     * and a file-kind resolve with an mpegurl mime is honestly refused there instead of
     * silently becoming a fake download.
     *
     * 9 Dec 2026 (G4): the same shape holds for DASH, and the old code had no DASH branch at
     * all — a DASH descriptor fell through to progressive, so a DASH keep fetched an .mpd
     * manifest as if it were a byte-range file. A genuine DASH manifest (dash mime, .mpd URL,
     * kind "dash"/"dash_manifest") now routes to KIND_DASH, with the same file-signal guards:
     * a manifest is text and never reaches [PLAYLIST_SIZE_CEILING_BYTES].
     */
    fun linkKindFor(
        mimeType: String?,
        playUrl: String?,
        kind: String? = null,
        fileSizeBytes: Long? = null,
    ): String {
        val mime = mimeType?.lowercase().orEmpty()
        val urlPath = playUrl?.lowercase().orEmpty()
        val descriptorKind = kind?.lowercase().orEmpty()
        // 3 Dec 2026 (inventory 1-21): the descriptor's `kind` is
        // NON-DETERMINISTIC — a banked hit names the LINK's kind
        // ("playlist") while a live resolve names the resolve method
        // ("url"), so the same playlist link routes to the keep engine
        // when banked and to the device file when live (where `videoMime`
        // then refuses its mpegurl mime). Mime + size are the reliable
        // signals, so they are checked FIRST: a playlist-sized total with
        // an HLS mime is a manifest, never a title, whatever `kind` says.
        // A file-sized total still wins over a playlist kind (1-20),
        // because a manifest is never that large.
        val playlistSizedManifest = isPlaylistSized(fileSizeBytes) &&
            (mime.contains("mpegurl") || mime.contains("mp2t") || urlPath.contains(".m3u8"))
        if (playlistSizedManifest) return CacheCoordinator.KIND_HLS
        // 9 Dec 2026 (G4): the DASH twin of the rule above — a playlist-sized
        // total with a DASH mime or .mpd URL is a manifest, never a title,
        // whatever `kind` says (a live resolve names the method "url").
        val dashSizedManifest = isPlaylistSized(fileSizeBytes) &&
            (mime.contains("dash") || urlPath.contains(".mpd"))
        if (dashSizedManifest) return CacheCoordinator.KIND_DASH
        val namesAFile = descriptorKind in FILE_KINDS ||
            (fileSizeBytes != null && fileSizeBytes >= PLAYLIST_SIZE_CEILING_BYTES)
        if (namesAFile) return KIND_PROGRESSIVE
        // 9 Dec 2026 (G4): a DASH kind, DASH mime, or .mpd URL names a
        // manifest — never an HLS alias, never a progressive file.
        val dash = descriptorKind == KIND_DASH_MANIFEST || descriptorKind == "dash" ||
            mime.contains("dash") || urlPath.contains(".mpd")
        if (dash) return CacheCoordinator.KIND_DASH
        val hls = descriptorKind == KIND_PLAYLIST ||
            mime.contains("mpegurl") || mime.contains("vnd.apple.mpegurl") || urlPath.contains(".m3u8")
        return if (hls) CacheCoordinator.KIND_HLS else KIND_PROGRESSIVE
    }

    /**
     * Whether a resolve's file_size_bytes is a playlist manifest, not a title: a manifest is
     * text and never reaches [PLAYLIST_SIZE_CEILING_BYTES], while a kept title always does.
     * (1-20: the Doraemon 720p playlist was 1,157 bytes; carrying that as a keep's total
     * painted "1 KB" on a 1.2 GB download.)
     */
    fun isPlaylistSized(fileSizeBytes: Long?): Boolean =
        fileSizeBytes != null && fileSizeBytes > 0 && fileSizeBytes < PLAYLIST_SIZE_CEILING_BYTES

    /** The default progressive kind stored on a task when nothing marks it as HLS. */
    const val KIND_PROGRESSIVE = "progressive"

    /** The descriptor kind for a genuine playlist link. */
    const val KIND_PLAYLIST = "playlist"

    /** The descriptor kind for a genuine DASH manifest link (the server's own classification). */
    const val KIND_DASH_MANIFEST = "dash_manifest"

    /** Descriptor kinds that name a single file (the server's own classification). */
    val FILE_KINDS = setOf("file", "url", "direct", "resolve", "download", "external")

    /**
     * A resolve file_size_bytes at or above this is a file, never a playlist manifest.
     * (1 MiB: a manifest is a text file of a few KB at most — the Doraemon one was 1,157
     * bytes — while a kept title is hundreds of MB.)
     */
    const val PLAYLIST_SIZE_CEILING_BYTES = 1_048_576L
}
