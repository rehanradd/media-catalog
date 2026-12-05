package com.raddstream.app.data.cache

import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

/**
 * Room row for one progressive-download / ahead-buffer task.
 *
 * Follows the existing `data/local/FavoritePost.kt` pattern (plain data class, [PrimaryKey],
 * `exportSchema = false`). Enums are stored as their [Enum.name] text so no [androidx.room.TypeConverter]
 * is required and a future enum value never crashes a read (tolerate unknowns, per `API_V2.md` §10.5).
 *
 * NOTE: this entity is inert until registered in [com.raddstream.app.data.local.AppDatabase] —
 * the exact registration/migration code lives in `docs/HANDOFF_appcache.md`. It is deliberately
 * NOT added to the DB here because this task may not edit existing files.
 *
 * Progress is tracked in BYTES ([downloadedBytes] / [verifiedPrefixBytes]) with percent derived
 * only for display, never used for resume math.
 */
@Entity(
    tableName = CacheTaskEntity.TABLE,
    indices = [
        Index(value = ["sourceKey"], unique = true),
        Index(value = ["state"]),
        Index(value = ["priority", "enqueueElapsedRealtime"]),
    ],
)
data class CacheTaskEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    /** [SourceIdentity.key] — stable across URL rotation; the join key to the file manifest. */
    val sourceKey: String,
    val releaseId: Long,
    val linkKind: String,
    /** Latest resolved URL; may be a rotating ephemeral one. Never used as an identity. */
    val currentUrl: String,
    /**
     * The opaque redirector handle this keep plays through (`/api/v1/stream?id=<handle>`).
     * It is OUR OWN identity, not a site or a server, and it is what the resolver re-reads to
     * rebuild the address after a URL rots — the resume path never re-fetches from scratch.
     */
    val resourceId: String? = null,
    /** The work title, for the Downloads list only. Carries no provenance. */
    val title: String = "",
    /** The quality rung label (for example "1080p · High bitrate"). Quality only, never a host. */
    val printLabel: String = "",
    val origin: String = CacheOrigin.AUTO_PREVIEW.name,
    val priority: String = CachePriority.AUTO_PREVIEW.name,
    val state: String = CacheTaskState.QUEUED.name,
    /** 0 when the server gave no Content-Length (ephemeral / unknown size). */
    val totalSizeBytes: Long = 0,
    val downloadedBytes: Long = 0,
    val verifiedPrefixBytes: Long = 0,
    val resumeToken: String = "",
    val attempt: Int = 0,
    /** Monotonic (elapsedRealtime) instant after which a failed task may retry. */
    val nextRetryAtElapsedRealtime: Long = 0,
    val enqueueElapsedRealtime: Long = 0,
    /** Wall clock, only for user-facing "saved on" text; never used for TTL math. */
    val createdAtWallClock: Long = System.currentTimeMillis(),
    /** Packed-season playback mapping: seconds into the file where this episode starts. */
    val playOffsetSeconds: Double = 0.0,
    val packTotalDurationSeconds: Double = 0.0,
    val lastError: String? = null,
) {
    /**
     * 1-23 hardening: the stored strings come from Room rows written by any
     * build, so an unknown name must never throw. `valueOf` throws
     * [IllegalArgumentException] on an unknown name — and these getters are
     * read on the coordinator, sweep and UI paths, so one stale row would
     * crash the app. An unknown value now falls back to the row's own
     * default (the same value the field defaults to): a task whose state
     * cannot be read is QUEUED (re-runnable, never deleted), a priority or
     * origin that cannot be read is AUTO_PREVIEW (the lower band,
     * TTL-managed). This is the tolerance the class KDoc already promises
     * ("a future enum value never crashes a read").
     */
    val priorityEnum: CachePriority get() =
        runCatching { CachePriority.valueOf(priority) }.getOrDefault(CachePriority.AUTO_PREVIEW)
    val originEnum: CacheOrigin get() =
        runCatching { CacheOrigin.valueOf(origin) }.getOrDefault(CacheOrigin.AUTO_PREVIEW)
    val stateEnum: CacheTaskState get() =
        runCatching { CacheTaskState.valueOf(state) }.getOrDefault(CacheTaskState.QUEUED)

    /** Percent, derived for the UI only. Returns null when size is unknown. */
    fun percent(): Int? = if (totalSizeBytes > 0)
        ((downloadedBytes * 100) / totalSizeBytes).toInt().coerceIn(0, 100) else null

    companion object {
        const val TABLE = "cache_tasks"
    }
}
