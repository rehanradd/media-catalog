package com.raddstream.app.data.local

import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

/**
 * Fix 4 (API response caching, Dec 2026): one cached API answer as one
 * row — the JSON the server sent, under the key that names the request.
 *
 * What it is for: the in-memory caches ([com.raddstream.app.repository.DetailMemoryCache]
 * for detail, [com.raddstream.app.repository.ApiResponseCache]'s map for
 * list pages) die with the process, so a cold start re-fetched every
 * title, search and rail even when the viewer had just seen them. This
 * table is the disk half: a repeat visit after a process death still
 * answers from the row when it is inside its TTL, instead of paying a
 * full round-trip.
 *
 * What it is not: a source of truth, or a second catalog. The payload is
 * the Gson JSON of exactly one answer ([com.raddstream.app.network.models.PostDetail],
 * [com.raddstream.app.repository.V2BrowsePage] or
 * [com.raddstream.app.network.models.PostsResponse]) — the same object the
 * network path already parsed, so a row can never answer anything the
 * server did not say. A row older than its kind's TTL is stale, never
 * fresh: the reader serves it once while a background refresh re-asks
 * (stale-while-revalidate) and never again after the refresh lands. Only
 * successes are stored, so a failed fetch cannot poison a later open.
 * Play/prepare responses are NEVER stored here — those must stay live.
 *
 * The key names the server too (like [com.raddstream.app.repository.DetailCacheKey]):
 * a viewer who switches catalog servers must never be served the old
 * server's answer for the same id or query. Rows are capped
 * ([com.raddstream.app.repository.API_RESPONSE_CACHE_MAX_ROWS]) by
 * pruning the oldest first, so a long browse cannot grow this table
 * without bound; the payloads are small (a list page is a few KB, a
 * detail up to ~441 KB) and the cap keeps the table to a few MB.
 */
@Entity(
    tableName = "api_response_cache",
    indices = [Index(value = ["cachedAtMs"])],
)
data class ApiResponseCacheEntity(
    @PrimaryKey
    val cacheKey: String,
    /** The Gson JSON of the cached answer. */
    val payload: String,
    /** Wall-clock milliseconds when the row was written. */
    val cachedAtMs: Long,
)
