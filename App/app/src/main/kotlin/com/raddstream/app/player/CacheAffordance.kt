package com.raddstream.app.player

import com.raddstream.app.brand.Brand

/**
 * Player-side computation behind the "watching → downloading" affordance (the app's
 * signature feature). Pure Kotlin — `CacheAffordanceTest` pins the math. The engine is only
 * consulted through [ProgressiveCacheEngine]; without it ([CacheEngineHolder.engine] == null)
 * the affordance reports [KeepUiState.Unavailable] instead of pretending.
 */

sealed class KeepUiState {
    /** No engine wired into [CacheEngineHolder] yet — hide the chip, honestly labeled. */
    object Unavailable : KeepUiState()

    /** Watching with a live preview copy: shows saved/remaining + a Keep action. */
    data class Watching(
        val savedBytes: Long,
        val totalBytes: Long?, // null → UI renders "? remaining"
        val isEstimate: Boolean,
        val expiringInMs: Long?, // preview TTL countdown, null → permanent/unknown
    ) : KeepUiState()

    /** Keep requested, engine still fetching the rest. */
    data class Keeping(val savedBytes: Long, val totalBytes: Long?, val bytesPerSec: Long) : KeepUiState()

    /** Fully kept — offline playable (possibly app-private, message carried). */
    data class Stored(val playableOffline: Boolean, val note: String?) : KeepUiState()

    /** Hostile reality carrying a user-visible reason. */
    data class Blocked(val state: CacheState, val message: String) : KeepUiState()
}

object CacheAffordance {

    /**
     * Byte estimate from time progress when the engine has not adopted the session yet:
     * `floor(bufferedFraction × totalBytes)` — conservative (never overstates what was saved).
     * Returns null when the total size is unknown.
     */
    fun estimateBytesSaved(bufferedMs: Long, durationMs: Long, totalBytes: Long?): Long? {
        if (totalBytes == null || totalBytes <= 0 || durationMs <= 0) return null
        val fraction = (bufferedMs.toFloat() / durationMs.toFloat()).coerceIn(0f, 1f)
        return (fraction * totalBytes).toLong()
    }

    fun remaining(savedBytes: Long, totalBytes: Long?): Long? =
        totalBytes?.let { (it - savedBytes).coerceAtLeast(0) }

    /**
     * SC.7: the living progress of a Keep, 0..1 — the ring drawn on the poster while
     * the copy runs. Null when the total size is unknown: the UI then shows saved
     * bytes only and never a 0% ring, because "Keeping 0 B of 3.05 GB" (Session 120)
     * was a lie the player told about a copy that had not started, and a ring at 0%
     * is the same lie in a circle. Only [KeepUiState.Keeping] has a ring — a
     * Watching preview's buffered fraction is a different number (how much of the
     * stream is buffered, not how much of the file is kept) and must not wear one.
     */
    fun keepingProgress(state: KeepUiState): Float? =
        if (state is KeepUiState.Keeping) {
            state.totalBytes?.takeIf { it > 0 }?.let {
                (state.savedBytes.toFloat() / it.toFloat()).coerceIn(0f, 1f)
            }
        } else {
            null
        }

    /** Map engine snapshot (+ nothing else) into UI state. */
    fun uiStateFor(snapshot: CacheSnapshot?, keepRequested: Boolean): KeepUiState {
        if (snapshot == null) {
            // No engine data at all — never invent progress. keepRequested=true just means the
            // user tapped Keep on a build where the engine isn't wired yet.
            return KeepUiState.Unavailable
        }
        val expiringIn = snapshot.previewExpiresAt?.let {
            (it - System.currentTimeMillis()).coerceAtLeast(0)
        }
        return when (snapshot.state) {
            CacheState.PROGRESSIVE -> KeepUiState.Watching(
                savedBytes = snapshot.bytesSaved,
                totalBytes = snapshot.totalBytes,
                isEstimate = snapshot.isEstimate,
                expiringInMs = expiringIn,
            )
            CacheState.KEEPING -> KeepUiState.Keeping(
                savedBytes = snapshot.bytesSaved,
                totalBytes = snapshot.totalBytes,
                bytesPerSec = snapshot.bytesPerSec,
            )
            CacheState.STORED -> KeepUiState.Stored(playableOffline = true, note = null)
            CacheState.APP_PRIVATE_ONLY -> KeepUiState.Stored(
                playableOffline = true,
                note = Brand.copy("cache_locked_notice"),
            )
            CacheState.INTERRUPTED -> KeepUiState.Blocked(
                CacheState.INTERRUPTED,
                // Screenshot-fix D5 (2026-11-16): the old message named the
                // saved bytes ("will resume from 128.4 MB") and the toast
                // cut it mid-word — "Keep interrupted — will res...". The
                // byte count already rides on the Keep chip; the toast
                // only needs the outcome, in 30 characters.
                "Keep interrupted — will resume",
            )
            CacheState.STORAGE_FULL -> KeepUiState.Blocked(
                CacheState.STORAGE_FULL,
                "Storage full — free space to keep this file",
            )
            CacheState.EXPIRED -> KeepUiState.Blocked(
                CacheState.EXPIRED,
                "Preview expired (auto-deleted after TTL)",
            )
            CacheState.FAILED -> KeepUiState.Blocked(CacheState.FAILED, "Cache engine failed")
        }
    }

    /** Build the adopt handoff from live player numbers. See contract rules in CacheContract.kt. */
    fun buildAdoptRequest(
        key: CacheSessionKey,
        snapshot: CacheSnapshot?,
        positionMs: Long,
        bufferedMs: Long,
        durationMs: Long,
        expectedTotalBytes: Long?,
        resumable: Boolean,
        printLabel: String,
        title: String = "",
        postId: Int = 0,
    ): AdoptRequest {
        val authoritative = snapshot?.takeIf { !it.isEstimate }?.bytesSaved
        val estimate = estimateBytesSaved(bufferedMs, durationMs, expectedTotalBytes ?: snapshot?.totalBytes)
        val bytes = authoritative ?: estimate ?: 0L
        return AdoptRequest(
            key = key,
            url = key.url,
            fetchedBytesSoFar = bytes,
            isByteCursorKnown = authoritative != null,
            positionMs = positionMs,
            bufferedMs = bufferedMs,
            durationMs = durationMs,
            expectedTotalBytes = expectedTotalBytes ?: snapshot?.totalBytes,
            resumable = resumable,
            printLabel = printLabel,
            title = title,
            sharesCacheStorage = snapshot != null,
            postId = postId,
        )
    }

    fun formatBytes(bytes: Long): String = when {
        bytes >= 1_000_000_000L -> String.format("%.2f GB", bytes / 1_000_000_000.0)
        bytes >= 1_000_000L -> String.format("%.1f MB", bytes / 1_000_000.0)
        bytes >= 1_000L -> String.format("%.1f KB", bytes / 1_000.0)
        else -> "$bytes B"
    }

    /** "1.2 GB of 4.5 GB" style chip text; unknown total handled. */
    fun chipText(state: KeepUiState): String = when (state) {
        is KeepUiState.Watching -> {
            val saved = formatBytes(state.savedBytes)
            val total = state.totalBytes?.let { " of ${formatBytes(it)}" } ?: ""
            val approx = if (state.isEstimate) "~" else ""
            "$approx$saved$total saved"
        }
        // Session 120: this used to read "Keeping 0 B of 3.05 GB", which on a
        // start that never lands reads as "the player is downloading the whole
        // file before it will play". It is not: playback streams from the
        // redirector at once and the keep is a background copy — a bounded
        // ~40 MiB ahead-window while watching, the whole file only after the
        // viewer taps Keep — so the chip says what it is (a background copy)
        // and never quotes the full file size as a download still owed.
        is KeepUiState.Keeping ->
            "Saving a copy in the background" +
                (if (state.bytesPerSec > 0) " · ${formatBytes(state.bytesPerSec)}/s" else "")
        is KeepUiState.Stored -> "Kept ✓" + (state.note?.let { " · $it" } ?: "")
        is KeepUiState.Blocked -> state.message
        KeepUiState.Unavailable -> "Keep unavailable"
    }

    /**
     * The time-row form of [chipText]: the scrubber/time row gives the keep
     * status a 110dp slot ([KeepTimeRowStatus]), and the full sentences do
     * not fit it — screenshot pass 2 (30 Nov 2026) caught a live channel
     * reading "Kept ✓ · Playable i…" mid-word, and "Saving a copy in the
     * background · 1.2 MB/s" (31+ chars) and "40.0 MB of 3.05 GB saved"
     * (26 chars) truncate the same way. The row is a status chip, not the
     * explanation: the dropped half lives where there is room for it — the
     * lock note in the keep sheet, the total in the keep sheet, the rate
     * on the progress ring. Every form here is ≤ 20 characters, which the
     * 110dp slot holds at 11sp. Blocked never rides the row at all (its own
     * full-width line, frame-audit P3); it is listed only so the when stays
     * exhaustive and honest if the gate ever changes.
     */
    fun timeRowChipText(state: KeepUiState): String = when (state) {
        is KeepUiState.Watching -> "${formatBytes(state.savedBytes)} saved"
        is KeepUiState.Keeping -> "Saving a copy"
        is KeepUiState.Stored -> "Kept ✓"
        is KeepUiState.Blocked -> state.message
        KeepUiState.Unavailable -> "Keep unavailable"
    }
}
