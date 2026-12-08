package com.raddstream.app.repository

import com.google.gson.Gson
import com.raddstream.app.data.local.ApiResponseCacheDao
import com.raddstream.app.data.local.ApiResponseCacheEntity
import com.raddstream.app.network.buildRaddGson

/**
 * Fix 4 (API response caching, Dec 2026): the short-TTL cache for the
 * API answers the audit found uncached — detail, search results and
 * browse pages ([com.raddstream.app.network.models.PostDetail],
 * [V2BrowsePage], [PostsResponse]).
 *
 * Two layers, one TTL each:
 * - Memory: a parsed-object LRU, capped at [API_RESPONSE_CACHE_MAX_MEMORY_ENTRIES]
 *   entries. A repeat visit in this process answers from the object itself:
 *   zero network calls, zero parse, zero disk read.
 * - Room ([ApiResponseCacheDao]): the same answer as Gson JSON, so a
 *   repeat visit after a process death still answers from disk while the
 *   row is fresh. A Room hit promotes its parsed object into memory, so
 *   the next read is the fast one.
 *
 * Freshness is per kind, not per row: the caller passes the TTL
 * (detail 10 min, search 5 min, browse 10 min — [SEARCH_TTL_MS],
 * [BROWSE_TTL_MS], [DETAIL_MEMORY_CACHE_TTL_MS]). [getFresh] answers
 * only inside the TTL; [getStale] answers at any age, so the caller can
 * serve a stale copy while a background refresh re-asks
 * (stale-while-revalidate). Only successes are ever [put]: a failed
 * fetch writes nothing, so a failure cannot poison a later open, and a
 * corrupt row (a payload Gson cannot parse) reads as a miss, never a
 * crash. Play/prepare responses are never put here — those must stay live.
 *
 * Threading: the repository is a `@Singleton` read from many scopes, so
 * every memory access is synchronized on the map itself, and the Room
 * read never holds that lock (a suspend call under a synchronized block
 * would block every other reader for a disk round-trip). The map is
 * access-ordered, so the eldest entry is the least-recently-used one.
 * The clock is injectable so tests can age an entry without waiting.
 *
 * The DAO is nullable, like the repository's FTS DAO: the tests that
 * build the repository by hand get the memory layer only, and the
 * memory layer alone is already the repeat-visit win.
 */
class ApiResponseCache(
    private val dao: ApiResponseCacheDao? = null,
    private val gson: Gson = buildRaddGson(),
    private val nowMs: () -> Long = System::currentTimeMillis,
    private val maxMemoryEntries: Int = API_RESPONSE_CACHE_MAX_MEMORY_ENTRIES,
) {
    private data class Entry(val value: Any, val cachedAtMs: Long)

    private val memory = object : LinkedHashMap<String, Entry>(32, 0.75f, true) {
        override fun removeEldestEntry(
            eldest: MutableMap.MutableEntry<String, Entry>,
        ): Boolean = size > maxMemoryEntries
    }

    /**
     * The cached answer for [key] while it is inside [ttlMs], or null
     * when absent or stale. A stale memory entry is dropped on read; a
     * stale Room row is left where it is, for [getStale] to serve.
     */
    suspend fun <T : Any> getFresh(key: String, ttlMs: Long, clazz: Class<T>): T? {
        memoryGet(key)?.let { entry ->
            if (nowMs() - entry.cachedAtMs > ttlMs) {
                memoryRemove(key)
                return@let
            }
            cast(entry.value, clazz)?.let { return it }
        }
        val row = dao?.let { runCatching { it.get(key) }.getOrNull() } ?: return null
        if (nowMs() - row.cachedAtMs > ttlMs) return null
        return parse(row.payload, clazz)?.also { memoryPut(key, it, row.cachedAtMs) }
    }

    /**
     * The cached answer for [key] at any age, or null when absent or
     * unparseable. The caller serves this while a background refresh
     * re-asks — a stale copy is better than a spinner on a repeat visit,
     * and the refresh replaces it before the next open.
     */
    suspend fun <T : Any> getStale(key: String, clazz: Class<T>): T? {
        memoryGet(key)?.let { entry ->
            cast(entry.value, clazz)?.let { return it }
        }
        val row = dao?.let { runCatching { it.get(key) }.getOrNull() } ?: return null
        return parse(row.payload, clazz)?.also { memoryPut(key, it, row.cachedAtMs) }
    }

    /**
     * Store [value] under [key], in memory and (best-effort) in Room.
     * A Room failure never fails the caller: the memory write already
     * landed, and the next process simply re-fetches. A value Gson
     * cannot write stores nothing at all — the caller already has its
     * answer in hand, and a missing row is only a miss.
     */
    suspend fun put(key: String, value: Any) {
        val json = runCatching { gson.toJson(value) }.getOrNull() ?: return
        val at = nowMs()
        memoryPut(key, value, at)
        val dao = dao ?: return
        runCatching {
            dao.upsert(ApiResponseCacheEntity(cacheKey = key, payload = json, cachedAtMs = at))
            dao.pruneTo(API_RESPONSE_CACHE_MAX_ROWS)
        }
    }

    @Synchronized
    fun clearMemory() {
        memory.clear()
    }

    @Synchronized
    fun memorySize(): Int = memory.size

    @Synchronized
    private fun memoryGet(key: String): Entry? = memory[key]

    @Synchronized
    private fun memoryPut(key: String, value: Any, cachedAtMs: Long) {
        memory[key] = Entry(value, cachedAtMs)
    }

    @Synchronized
    private fun memoryRemove(key: String) {
        memory.remove(key)
    }

    private fun <T : Any> cast(value: Any, clazz: Class<T>): T? =
        runCatching { clazz.cast(value) }.getOrNull()

    private fun <T : Any> parse(json: String, clazz: Class<T>): T? =
        runCatching { gson.fromJson(json, clazz) }.getOrNull()
}

/** A cached search answer stays fresh for 5 minutes. */
const val SEARCH_TTL_MS: Long = 5L * 60L * 1000L

/** A cached browse answer stays fresh for 10 minutes. */
const val BROWSE_TTL_MS: Long = 10L * 60L * 1000L

/** The most parsed list/detail answers one process keeps in memory. */
const val API_RESPONSE_CACHE_MAX_MEMORY_ENTRIES: Int = 32

/** The most cached answers Room keeps, oldest pruned first. */
const val API_RESPONSE_CACHE_MAX_ROWS: Int = 200
