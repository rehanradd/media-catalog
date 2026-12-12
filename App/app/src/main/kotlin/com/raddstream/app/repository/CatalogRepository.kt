package com.raddstream.app.repository

import android.util.Log
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.local.ApiResponseCacheDao
import com.raddstream.app.data.local.CatalogFtsDao
import com.raddstream.app.data.local.CatalogFtsEntity
import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.bearerHeader
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import com.raddstream.app.network.models.ContactRequest
import com.raddstream.app.network.models.FacetsResponse
import com.raddstream.app.network.models.LiveFillRequest
import com.raddstream.app.network.models.LiveTvChannelsResponse
import com.raddstream.app.network.models.Person
import com.raddstream.app.network.models.PlayBundle
import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.PostDetail
import com.raddstream.app.network.models.PostsResponse
import com.raddstream.app.network.models.SeasonArtwork
import com.raddstream.app.network.models.StatsResponse
import com.raddstream.app.network.models.StreamResponse
import com.raddstream.app.network.models.SuggestItem
import com.raddstream.app.network.models.VipRemoteConfig
import com.raddstream.app.network.models.DownloadPrepareRequest
import com.raddstream.app.network.models.DownloadPrepareResponse
import com.raddstream.app.network.models.EpisodeOffsetRequest
import com.raddstream.app.network.models.LinkReportRequest
import com.raddstream.app.network.models.WirePlayRequest
import com.raddstream.app.network.models.WireRecipe
import com.raddstream.app.player.Coverage
import com.raddstream.app.player.MediaSegment
import com.raddstream.app.player.recipe.RecipePlan
import com.raddstream.app.player.toMediaSegment
import com.raddstream.app.player.toPlayerCoverage
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean
import javax.inject.Inject
import javax.inject.Singleton
import retrofit2.HttpException

@Singleton
class CatalogRepository @Inject constructor(
    private val apiProvider: ApiProvider,
    private val settingsRepository: ServerSettingsRepository,
    /**
     * Feel-instant S3c: the on-device search index. Null in the tests that
     * build this repository by hand — then the list routes keep their
     * in-memory cache and simply do not seed the index.
     */
    private val catalogFtsDao: CatalogFtsDao? = null,
    /**
     * Fix 4 (API response caching, Dec 2026): the Room half of the
     * short-TTL response cache. Null in the tests that build this
     * repository by hand — then the routes keep their in-memory cache
     * and simply do not survive a process death.
     */
    private val apiResponseCacheDao: ApiResponseCacheDao? = null,
) {
    /**
     * F9 (Batch B): the last few hundred list rows, by post id, in memory.
     * A detail load that fails (offline, 429, 5xx) still knows the title,
     * poster and year — because the viewer just tapped it in a list this
     * process already fetched — so the error screen can name the title
     * instead of a bare "Couldn't load this title". Populated by the list
     * routes only (never by detail: a failed detail must not cache its own
     * absence); capped, so a long browse cannot grow it without bound; and
     * a miss is simply "no fallback", never an error. The rows are the
     * server's own, minutes old at most — good enough to name a title, and
     * never used as a substitute for the detail itself.
     */
    private val postCache = ConcurrentHashMap<Int, Post>()
    private val workCache = ConcurrentHashMap<Long, Post>()

    /**
     * App-speed (Nov 2026): the parsed-detail memory cache
     * ([DetailMemoryCache]) — the fast layer under the S1 OkHttp disk
     * cache. A repeat open of a title this process already parsed answers
     * from memory: zero network calls, zero parse. Created here, not
     * injected: the repository's `@Inject` constructor cannot take a
     * clock, and the cache needs none — its own tests drive it directly.
     */
    private val detailMemoryCache = DetailMemoryCache()

    /**
     * Fix 4 (API response caching, Dec 2026): the short-TTL cache for
     * detail, search and browse answers — memory first, Room second, so
     * a repeat visit answers without a round-trip and a repeat visit
     * after a process death answers from disk while the row is fresh.
     * Detail also keeps its parsed-object memory cache above; this one
     * is the layer that survives the process.
     */
    private val apiResponseCache = ApiResponseCache(apiResponseCacheDao)

    /**
     * Fix 4: the keys with a stale-while-revalidate refresh already in
     * flight — a second stale serve for the same key returns the stale
     * copy without launching a second refresh. A set, not a map: the
     * job itself holds the work, the key only dedupes it.
     */
    private val refreshingKeys = ConcurrentHashMap.newKeySet<String>()

    /**
     * Fix 4: the scope stale serves revalidate on. Process-lifetime, like
     * the repository itself — a refresh that outlives the screen that
     * triggered it is the point, not a leak: it lands the fresh answer
     * in the cache for the next open. Never cancelled, so a refresh is
     * only ever cut short by its own failure, which is swallowed.
     */
    private val refreshScope: CoroutineScope by lazy {
        CoroutineScope(SupervisorJob() + Dispatchers.IO)
    }

    /**
     * Fix 4: one cache key for one list request — the kind, the server
     * and every parameter that changes the answer, in order. Nulls read
     * as empty, lists as comma-joined, so two calls that would ask the
     * server the same question share one entry, and two calls that would
     * ask different questions never share one. The server is part of the
     * key for the same reason it is part of [DetailCacheKey]: a viewer
     * who switches catalog servers must never be served the old server's
     * page for the same query.
     */
    private fun listCacheKey(kind: String, server: String, vararg parts: Any?): String =
        buildString {
            append(kind)
            append('|')
            append(server)
            for (part in parts) {
                append('|')
                append(
                    when (part) {
                        is List<*> -> part.joinToString(",")
                        else -> part?.toString().orEmpty()
                    },
                )
            }
        }

    /**
     * Fix 4: one Room key for one parsed detail — the same identity as
     * [DetailCacheKey], flattened. The audio rides along because the
     * server orders the tiers by the preferred audio, so the same title
     * in two languages can answer differently.
     */
    private fun detailRoomKey(key: DetailCacheKey): String = when (key) {
        is DetailCacheKey.V1 -> "detail:v1:${key.postId}|${key.server}|${key.audio.orEmpty()}"
        is DetailCacheKey.V2 -> "detail:v2:${key.workId}|${key.server}|${key.audio.orEmpty()}"
    }

    /**
     * Fix 4: the fetch with its cache around it — fresh inside [ttlMs]
     * answers with no network call; stale answers at once AND re-asks in
     * the background, so the next open is fresh; a miss fetches, stores
     * the success and answers it. A fetch that answers null stores
     * nothing: a failure must never poison a later open. A fetch that
     * throws on the miss path throws exactly as it did before the cache
     * existed — the callers that fall back on null and the callers that
     * catch a throw both keep their contract; only the stale path
     * swallows the refresh's failure, because the stale copy already
     * answered.
     */
    private suspend fun <T : Any> cachedFetch(
        key: String,
        ttlMs: Long,
        clazz: Class<T>,
        fetch: suspend () -> T?,
    ): T? {
        apiResponseCache.getFresh(key, ttlMs, clazz)?.let { return it }
        apiResponseCache.getStale(key, clazz)?.let { stale ->
            launchBackgroundRefresh(key) {
                val fresh = try {
                    fetch()
                } catch (ex: CancellationException) {
                    throw ex
                } catch (_: Exception) {
                    null
                }
                if (fresh != null) apiResponseCache.put(key, fresh)
            }
            return stale
        }
        val fresh = fetch() ?: return null
        apiResponseCache.put(key, fresh)
        return fresh
    }

    /**
     * Fix 4: [cachedFetch] for a fetch that never answers null (the v1
     * list routes) — the answer is the page, never a null the caller
     * would have to explain. The `error` is unreachable by construction
     * (a null here would mean the fetch answered null), and says so.
     */
    private suspend fun <T : Any> cachedFetchValue(
        key: String,
        ttlMs: Long,
        clazz: Class<T>,
        fetch: suspend () -> T,
    ): T = cachedFetch(key, ttlMs, clazz, fetch)
        ?: error("cachedFetch answered null for a fetch that never answers null: $key")

    /**
     * Fix 4: re-ask [key] in the background, once at a time. A cancelled
     * refresh is rethrown (a cancelled scope must end cancelled, never
     * swallow into silence); any other failure is dropped — the stale
     * copy already answered, and a failed refresh is a miss on the next
     * open, never an error on this one.
     */
    private fun launchBackgroundRefresh(key: String, refresh: suspend () -> Unit) {
        if (!refreshingKeys.add(key)) return
        refreshScope.launch {
            try {
                try {
                    refresh()
                } catch (ex: CancellationException) {
                    throw ex
                } catch (_: Exception) {
                    // Dropped: see the KDoc above.
                }
            } finally {
                refreshingKeys.remove(key)
            }
        }
    }

    /**
     * The server this process is talking to, for the memory-cache key — a
     * viewer who switches catalog servers must never be served the old
     * server's detail for the same id. The provider answers from its own
     * in-memory cache once a client exists, so this is a cheap read, not a
     * store read; "" when no server is configured, in which case the fetch
     * fails before any answer could be cached.
     */
    private suspend fun cacheServer(): String =
        runCatching { apiProvider.currentBaseUrl() }.getOrNull() ?: ""

    /**
     * Feel-instant S3c: every list page feeds the on-device search index as
     * well as the in-memory fallback cache, so the index grows from the
     * traffic the viewer already caused — no new endpoint, no new call. A
     * row with no readable title indexes nothing. Best-effort by design:
     * the write is a Room suspend call on Room's own executor, and a
     * failure there must never fail the list that already answered.
     */
    suspend fun cachePosts(posts: List<Post>) {
        if (postCache.size > POST_CACHE_MAX) postCache.clear()
        if (workCache.size > POST_CACHE_MAX) workCache.clear()
        for (post in posts) {
            if (post.id > 0) postCache[post.id] = post
            val wId = post.workId
            if (wId != null && wId > 0) workCache[wId] = post
        }
        indexPosts(posts)
    }

    private suspend fun indexPosts(posts: List<Post>) {
        val dao = catalogFtsDao ?: return
        val entries = posts.mapNotNull { it.toCatalogFtsEntry() }
            .distinctBy { it.title to it.year to it.type }
        if (entries.isEmpty()) return
        runCatching { dao.upsert(entries) }
    }

    /**
     * Feel-instant S3c: a detail load seeds its one title too — a title
     * opened from a deep link never passed through a list, so without this
     * the index would never learn it. Same best-effort rule as [indexPosts].
     */
    private suspend fun indexDetail(detail: PostDetail) {
        val dao = catalogFtsDao ?: return
        val entry = detail.toCatalogFtsEntry() ?: return
        runCatching { dao.upsert(listOf(entry)) }
    }

    fun cachedPost(postId: Int, workId: Long = -1L): Post? =
        postCache[postId] ?: workId.takeIf { it > 0 }?.let { workCache[it] }

    suspend fun testAndSaveServer(serverUrl: String): StatsResponse {
        val normalizedUrl = com.raddstream.app.network.normalizeServerUrl(serverUrl)
        val stats = apiProvider.forServer(normalizedUrl).getStats()
        settingsRepository.saveServerUrl(normalizedUrl)
        return stats
    }

    suspend fun getStats(): StatsResponse = apiProvider.current().getStats()

    private val connectionWarmed = AtomicBoolean(false)

    /**
     * Session 153 — warm the connection once per process before the first
     * detail load: one cheap stats call through the same provider, so DNS +
     * TCP + the OkHttp pool are warm when the big v2 detail call goes out.
     * A first tap that fails before any byte leaves the device is a cold
     * connection, not a slow server; warming it here costs one small call
     * and never holds the detail back (failures are swallowed, and the
     * caller bounds the wait). Only the first call pays it.
     */
    suspend fun warmConnectionIfNeeded() {
        if (!connectionWarmed.compareAndSet(false, true)) return
        runCatching { getStats() }
    }

    /** Live TV channels from the server-side registry (see `live_tv.py`). */
    suspend fun getLiveTvChannels(
        category: String? = null,
    ): LiveTvChannelsResponse = apiProvider.current().getLiveTvChannels(category)

    /**
     * GET /api/v1/person — one cast member's TMDb photo + bio. Cached
     * per process (hits and misses alike, keyed on the lowercased name)
     * so a detail page with 12 cast members never re-asks for a photo
     * it already holds this session; the server already caches 24 h,
     * this only saves the phone→server round trip. A 404 is null — no
     * such person, never a wrong photo — and a null is remembered too,
     * for the same reason the server caches its misses. Any other failure
     * propagates: the caller decides between "unavailable" and a retry.
     * (Misses live in their own set: ConcurrentHashMap forbids null
     * values, so a cached miss cannot sit in the same map.)
     */
    private val personCache = ConcurrentHashMap<String, Person>()
    private val personMisses = ConcurrentHashMap.newKeySet<String>()

    suspend fun getPerson(name: String): Person? {
        val key = name.lowercase()
        personCache[key]?.let { return it }
        if (personMisses.contains(key)) return null
        val person = try {
            val response = apiProvider.current().getPerson(name)
            // A 200 with success:false is treated as no person — the
            // same answer the 404 gives, without inventing a photo.
            if (response.success) response.data else null
        } catch (ex: CancellationException) {
            // A cancelled load is not a failed load: rethrow, and cache
            // nothing — the next open re-asks.
            throw ex
        } catch (ex: HttpException) {
            if (ex.code() == 404) null else throw ex
        }
        if (person != null) personCache[key] = person else personMisses.add(key)
        return person
    }

    suspend fun getPosts(
        query: String? = null,
        type: String? = null,
        industry: String? = null,
        genre: String? = null,
        language: String? = null,
        quality: String? = null,
        sort: String? = null,
        freeOnly: Boolean? = null,
        workRef: String? = null,
        page: Int = 1,
        limit: Int = 20,
    ): PostsResponse {
        // Fix 4: a query-bearing page is a search answer (5 min), any
        // other list is a browse answer (10 min) — the same page the
        // v2 routes cache, under the same TTLs, so a repeat search or a
        // revisited rail answers from the cache instead of re-fetching.
        val ttlMs = if (!query.isNullOrBlank()) SEARCH_TTL_MS else BROWSE_TTL_MS
        val key = listCacheKey(
            "list:v1", cacheServer(), query?.trim(), type, industry, genre,
            language, quality, sort, freeOnly, workRef, page, limit,
        )
        return cachedFetchValue(key, ttlMs, PostsResponse::class.java) {
            val response = apiProvider.current().getPosts(
                query = query?.takeIf(String::isNotBlank),
                type = type,
                industry = industry,
                genre = genre,
                language = language,
                quality = quality,
                sort = sort,
                freeOnly = freeOnly,
                workRef = workRef,
                page = page,
                limit = limit,
            )
            // F9 (Batch B): every list page feeds the fallback cache, so a
            // detail tap on one of these rows can still name its title when
            // the detail call itself fails.
            cachePosts(response.results)
            response
        }
    }

    /**
     * GET /api/v1/trending — the "Most copies" rail's own route. Throws
     * like [getPosts]; the caller ([HomeViewModel.loadSection]) falls back
     * to the `sort=trending` list when the route is unavailable, so an old
     * server never loses the rail.
     */
    suspend fun getTrending(
        type: String? = null,
        page: Int = 1,
        limit: Int = 20,
    ): PostsResponse {
        // Fix 4: the "Most copies" rail is a browse answer (10 min) — a
        // revisit inside the window answers from the cache.
        val key = listCacheKey("trending:v1", cacheServer(), type, page, limit)
        return cachedFetchValue(key, BROWSE_TTL_MS, PostsResponse::class.java) {
            val response = apiProvider.current().getTrending(
                type = type,
                page = page,
                limit = limit,
            )
            cachePosts(response.results)
            response
        }
    }

    /**
     * GET /api/v1/related — "Because you watch" for one seed post id.
     * Throws like [getPosts]; an empty page is a rail with nothing to
     * show, not an error.
     */
    suspend fun getRelated(
        workId: Int,
        page: Int = 1,
        limit: Int = 20,
    ): PostsResponse {
        // Fix 4: the "Because you watch" rail is a browse answer (10 min).
        val key = listCacheKey("related:v1", cacheServer(), workId, page, limit)
        return cachedFetchValue(key, BROWSE_TTL_MS, PostsResponse::class.java) {
            val response = apiProvider.current().getRelated(
                workId = workId,
                page = page,
                limit = limit,
            )
            cachePosts(response.results)
            response
        }
    }

    /**
     * GET /api/v1/facets — the browse jump-off chips. Null on any failure,
     * like [browseWorksV2]: a chips call that fails must never fail the
     * Home load it was helping, and the screen must not pretend the
     * silence means "no genres exist". An empty response is NOT null:
     * the server answered and has no facets.
     */
    suspend fun getFacets(): FacetsResponse? {
        return try {
            apiProvider.current().getFacets()
        } catch (_: HttpException) {
            null
        } catch (_: IOException) {
            null
        }
    }

    /**
     * GET /api/v2/suggest while typing. Never throws: a blocked route (the
     * live nginx allow-list covers it since the rev-7 deploy, so a 403 now
     * means something else), an old server or a dead socket all answer
     * the same way — null, which the caller
     * reads as "suggestions unavailable", distinct from an empty list (the
     * server answered and has no matches). A type-ahead that fails must
     * never fail the search it was helping, but the screen must not pretend
     * the silence means "no titles match".
     */
    suspend fun suggest(query: String): List<SuggestItem>? {
        if (query.trim().length < 2) return emptyList()
        return runCatching {
            apiProvider.current().suggest(query.trim(), limit = 5).items
        }.getOrNull()
    }

    /**
     * GET /api/v1/posts/{id} — one title's detail. Null when the call
     * could not be asked (provider not ready, a checked non-IO throw)
     * or the server answered with no detail (`success` false / no
     * data). An HTTP refusal (404/429/503) THROWS HttpException
     * instead of collapsing to null — DT-8 (Dec 2026): the old
     * collapse made a rate-limited or 503'd detail read as "This
     * title is not available on the connected server", a lie about
     * a title that is on the server (Swapped (2026), Revyl
     * ebaf8a8d — the title was present; the load was refused under
     * sweep load). The caller that can tell the difference is
     * DetailViewModel's fetchDetailWithRetry: it retries a 429/5xx
     * through isTransientDetailError and fails a 404 fast into
     * friendlyNetworkError's plain words. Every other caller
     * already treats a throw as a null (runCatching / try-catch),
     * so a refusal still answers null there — only Detail learns
     * what the refusal was.
     * `warm` asks the server to pre-resolve the auto tier's link while the
     * viewer is still on the detail screen (audit #1: the Play press then
     * answers from the resolved cache instead of paying a 5–11 s live
     * resolve). `audio` names the preferred audio language; the server
     * orders preferred-audio tiers first. Both default off, so the
     * compliance probe and the player-side re-read send the old request.
     *
     * App-speed (Nov 2026): a non-warm read serves the parsed detail from
     * the [DetailMemoryCache] — zero network calls, zero parse — and every
     * successful answer populates it. A warm read never serves from memory:
     * its job is the server-side pre-resolve, and serving from memory would
     * skip it.
     */
    suspend fun getPostDetail(postId: Int, warm: Boolean = false, audio: String? = null): PostDetail? {
        val audioKey = audio?.takeIf { it.isNotBlank() }
        val cacheKey = DetailCacheKey.V1(postId, cacheServer(), audioKey)
        // App-speed: a non-warm read serves the parsed detail from memory.
        // A warm read never does — the warm call's job is the server-side
        // pre-resolve of the auto tier (audit #1), and serving from memory
        // would skip it, so the Play press would pay the live resolve
        // instead. The warm answer still populates the cache below, so the
        // player-side re-read right after this open hits memory.
        if (!warm) {
            detailMemoryCache.get(cacheKey)?.let { return it }
        }
        // Fix 4: the Room layer under the memory cache — a repeat open
        // after a process death answers from disk while the row is fresh
        // (10 min), and a stale row answers at once while a background
        // refresh re-asks. A warm read skips both layers: its job is the
        // server-side pre-resolve, and serving from disk would skip it
        // exactly like serving from memory would.
        val roomKey = detailRoomKey(cacheKey)
        if (!warm) {
            apiResponseCache.getFresh(roomKey, DETAIL_MEMORY_CACHE_TTL_MS, PostDetail::class.java)?.let { detail ->
                detailMemoryCache.put(cacheKey, detail)
                return detail
            }
            apiResponseCache.getStale(roomKey, PostDetail::class.java)?.let { stale ->
                detailMemoryCache.put(cacheKey, stale)
                launchBackgroundRefresh(roomKey) {
                    val fresh = try {
                        fetchPostDetailNetwork(postId, warm = false, audioKey)
                    } catch (ex: CancellationException) {
                        throw ex
                    } catch (_: Exception) {
                        null
                    }
                    if (fresh != null) apiResponseCache.put(roomKey, fresh)
                }
                return stale
            }
        }
        val detail = fetchPostDetailNetwork(postId, warm, audioKey) ?: return null
        detailMemoryCache.put(cacheKey, detail)
        apiResponseCache.put(roomKey, detail)
        return detail
    }

    /**
     * The network half of [getPostDetail]: one `GET /api/v1/posts/{id}`
     * round-trip, with the ask/failure contract the KDoc above spells
     * out. No cache reads or writes here — the caller owns those, so a
     * background refresh re-asks the network instead of re-serving the
     * stale row it is supposed to replace.
     */
    private suspend fun fetchPostDetailNetwork(
        postId: Int,
        warm: Boolean,
        audioKey: String?,
    ): PostDetail? {
        val response = try {
            apiProvider.current().getPostDetail(
                postId,
                warm = if (warm) "1" else null,
                audio = audioKey,
            )
        } catch (ex: CancellationException) {
            // A cancelled load is not a failed load: rethrow so the
            // coroutine ends cancelled instead of painting an error over a
            // screen the viewer already left (Session 155/156).
            throw ex
        } catch (ex: java.util.concurrent.CancellationException) {
            // The java.util sibling is not the coroutines one — it extends
            // IllegalStateException too, so without this line a cancelled
            // load would answer null and retry instead of aborting
            // (Session 156 parent fixup).
            throw ex
        } catch (ex: HttpException) {
            // DT-8 (Dec 2026): a refusal the server actually issued
            // (404/429/503) is not a missing title — rethrow it so the
            // caller can tell a refusal from a failure to ask. The
            // Detail load retries a 429/5xx and fails a 404 fast into
            // plain words; every other caller treats a throw as null.
            throw ex
        } catch (_: IllegalStateException) {
            // Session 155 (S2): the provider throwing "Connect to a catalog
            // server first" is a first-call readiness failure, not a server
            // refusal — the server IS configured (the brand default), and a
            // re-call succeeds. Null so the caller's retry re-asks instead
            // of hard-failing the first tap. Only the provider-not-ready
            // error is caught here: a dead socket still throws, so the
            // caller can tell a refusal from a failure to ask.
            return null
        } catch (_: RuntimeException) {
            // Session 157 (S4): the same failure-to-ask rule as the v2
            // path — a provider or client-build failure that is not the
            // not-ready error answers null so the caller's retry re-asks
            // instead of hard-failing the first tap. A dead socket still
            // throws (IOException is not a RuntimeException).
            return null
        } catch (ex: Exception) {
            // Session 158 (S5): the same failure-to-ask rule, for a
            // checked exception the catches above do not name. A dead
            // socket is NOT swallowed here: IOException is rethrown so
            // the caller can still tell a refusal from a failure to ask
            // (Session 155) — only a checked non-IO throw answers null,
            // and its class is logged for the next device run.
            if (ex is IOException) throw ex
            Log.w("CatalogRepository", "detail ask failed without a request: ${ex::class.java.simpleName}: ${ex.message}")
            return null
        }
        if (response.success && response.data != null) {
            indexDetail(response.data)
            return response.data
        }
        return null
    }

    /**
     * App-speed (Nov 2026): warm one title's detail into the memory
     * cache, so tapping it later opens instantly. Used by the Detail
     * screen for the first similar titles, once they have loaded. Never
     * throws and never returns anything: a prefetch is an optimisation,
     * and a failure here must leave the screen exactly as it was. The
     * callers' metered-data gate decides whether this runs at all — this
     * method only decides which route a row takes: a v2 row (a work id)
     * through the v2 detail, a v1 row through the v1 detail without the
     * warm flag (a prefetch must not spend the server-side pre-resolve
     * on a title nobody tapped). A row with neither id prefetches nothing.
     */
    suspend fun prefetchDetailFor(post: Post, audio: String? = null) {
        runCatching {
            val workId = post.workId
            if (workId != null && workId > 0) {
                getWorkDetailV2(workId, audio)
            } else if (post.id > 0) {
                getPostDetail(post.id, warm = false, audio = audio)
            }
        }
    }

    /**
     * GET /api/v2/browse (Phase 7, M1): one page of works. Null on ANY failure —
     * a 403 until the gate adds the route to nginx (the location ships in
     * this branch's ORACLE_DEPLOYMENT.md addendum), a 404, a dead socket — because
     * the caller falls back to the v1 list it already has, and a list that used
     * to load must never turn into an error for a call that is only an upgrade.
     * An empty page is NOT null here: the caller decides whether empty means
     * "fall back" (a type the v2 side cannot serve) or "no titles".
     */
    suspend fun browseWorksV2(
        type: String? = null,
        sort: String? = null,
        limit: Int = 20,
        cursor: String? = null,
        industries: List<String>? = null,
    ): V2BrowsePage? {
        // Fix 4: a browse page is a browse answer (10 min) — revisiting a
        // rail, or paging back to a page already walked, answers from the
        // cache. A null (any failure) still stores nothing.
        val key = listCacheKey(
            "browse:v2", cacheServer(), type, sort, limit, cursor, industries,
        )
        return cachedFetch(key, BROWSE_TTL_MS, V2BrowsePage::class.java) {
            val response = try {
                apiProvider.current().browseWorks(
                    type = type,
                    sort = sort,
                    limit = limit,
                    cursor = cursor,
                    industries = industries,
                )
            } catch (_: HttpException) {
                return@cachedFetch null
            } catch (_: IOException) {
                return@cachedFetch null
            } catch (ex: CancellationException) {
                throw ex
            } catch (_: Exception) {
                // Search-crash fix (2026-11-28): a Gson parse failure
                // (JsonSyntaxException, a RuntimeException) used to escape here
                // and crash callers that are not inside a catch. Null means
                // "fall back", exactly like an HTTP or IO failure.
                return@cachedFetch null
            }
            if (!response.ok) return@cachedFetch null
            val posts = response.items.map { it.toPost() }
            // F9 (Batch B): v2 browse pages feed the fallback cache too.
            cachePosts(posts)
            V2BrowsePage(
                posts = posts,
                nextCursor = response.nextCursor,
                hasMore = response.hasMore,
                totalEstimate = response.totalEstimate,
                totalCapped = response.totalCapped == true,
            )
        }
    }

    /**
     * GET /api/v2/search (Phase 7, M1): title search over the works ledger.
     * Null on any failure, like [browseWorksV2]. An empty page is NOT null:
     * the caller falls back to the v1 `q=` search when it is empty, because
     * only v1 matches cast — an actor query is the one query v2 cannot answer.
     */
    suspend fun searchWorksV2(
        query: String,
        sort: String? = null,
        limit: Int = 20,
        cursor: String? = null,
        type: String? = null,
        genres: List<String>? = null,
        industries: List<String>? = null,
        qualities: List<String>? = null,
    ): V2BrowsePage? {
        // Fix 4: a search page is a search answer (5 min) — re-running the
        // same query, or paging back to a page already walked, answers
        // from the cache. A null (any failure) still stores nothing.
        val key = listCacheKey(
            "search:v2", cacheServer(), query.trim(), sort, limit, cursor,
            type, genres, industries, qualities,
        )
        return cachedFetch(key, SEARCH_TTL_MS, V2BrowsePage::class.java) {
            val response = try {
                apiProvider.current().searchWorks(
                    query = query, sort = sort, limit = limit, cursor = cursor, type = type,
                    genres = genres, industries = industries, qualities = qualities,
                )
            } catch (_: HttpException) {
                return@cachedFetch null
            } catch (_: IOException) {
                return@cachedFetch null
            } catch (ex: CancellationException) {
                throw ex
            } catch (_: Exception) {
                // Search-crash fix (2026-11-28): same as browseWorksV2 — a Gson
                // parse failure must fall back to null, never escape to a caller
                // outside a catch. Cancellation still propagates.
                return@cachedFetch null
            }
            if (!response.ok) return@cachedFetch null
            val posts = response.items.map { it.toPost() }
            // F9 (Batch B): v2 search pages feed the fallback cache too.
            cachePosts(posts)
            V2BrowsePage(
                posts = posts,
                nextCursor = response.nextCursor,
                hasMore = response.hasMore,
                totalEstimate = response.totalEstimate,
                totalCapped = response.totalCapped == true,
            )
        }
    }

    /**
     * GET /api/v2/works/{id} (Phase 7, M1): one work, whole, mapped to the
     * [PostDetail] the detail screen already reads. Null on any failure, so the
     * caller falls back to the v1 detail it already has.
     *
     * Fix 7 (Dec 2026): the v2 detail now embeds the cast, the season
     * artwork and the real v1 post id (`v1_post_id`, `cast_names`,
     * `season_artwork`), so a detail open is one call instead of three.
     * The `work_ref` bridge below — one `GET /api/v1/posts?work_ref=…` to
     * name the work's v1 post, then one `GET /api/v1/posts/{id}` to read
     * the cast off it — stays as the fallback for old servers and works
     * with no folded post. Either way the mapped detail's `id` is the real
     * v1 post id, or 0 when neither resolved, never the work id: Room
     * favorites/history and the adult ledger key on it. A bridge failure
     * never fails the detail: the cast section simply hides, exactly as it
     * does on a v1 row with no cast data.
     */
    suspend fun getWorkDetailV2(workId: Long, audio: String? = null): PostDetail? =
        (fetchWorkDetailV2(workId, audio) as? V2DetailResult.Found)?.detail

    /**
     * POST /api/v2/enrich — fill one title's missing metadata, live.
     *
     * The detail screen fires this in the background when a detail shows
     * blank fields, and patches the screen from the returned `filled`
     * map (the server's field names: `rating`, `genres`, `synopsis`,
     * `cast`, `poster`, `backdrop`, …). Exactly one id: a v2 row sends
     * its work id, a v1 row its post id; neither is a request at all.
     *
     * Fail-open, like every other background call on this screen: any
     * failure — a 404/503 problem body, a dead socket, a client-build
     * failure — answers null, and the detail simply keeps the blanks it
     * already shows. A cancelled load is rethrown, never swallowed into
     * null (Session 155/156).
     */
    suspend fun enrichWorkDetail(workId: Long? = null, postId: Int? = null): Map<String, String>? {
        if (workId == null && postId == null) return null
        // The server takes exactly one id — a v2 row's work id wins over
        // its bridge post id, because the work is the canonical identity
        // and the server resolves the posts from it.
        val request = if (workId != null) {
            LiveFillRequest(workId = workId)
        } else {
            LiveFillRequest(postId = postId)
        }
        val response = try {
            apiProvider.current().enrichWorkDetail(request)
        } catch (ex: CancellationException) {
            throw ex
        } catch (ex: java.util.concurrent.CancellationException) {
            throw ex
        } catch (_: HttpException) {
            return null
        } catch (_: IOException) {
            return null
        } catch (_: RuntimeException) {
            return null
        } catch (ex: Exception) {
            Log.w("CatalogRepository", "enrich ask failed without a request: ${ex::class.java.simpleName}: ${ex.message}")
            return null
        }
        if (!response.ok) return null
        return response.filled
    }

    /**
     * Fetches v2 work detail while distinguishing transient network/server errors
     * ([V2DetailResult.TransientFailure]) from "not found" / readiness failures
     * ([V2DetailResult.Unavailable]), so [DetailViewModel] can show offline vs server
     * messages on v2 taps without breaking [getWorkDetailV2]'s null-on-error contract.
     *
     * App-speed (Nov 2026): a repeat fetch serves the parsed detail from
     * the [DetailMemoryCache] — zero network calls, zero parse — and every
     * successful fetch populates it. Only successes are stored; a
     * transient failure or an unavailable title leaves the cache alone, so
     * the caller's retry re-asks the network instead of re-answering a
     * failure.
     */
    suspend fun fetchWorkDetailV2(workId: Long, audio: String? = null): V2DetailResult {
        val audioKey = audio?.takeIf { it.isNotBlank() }
        val cacheKey = DetailCacheKey.V2(workId, cacheServer(), audioKey)
        detailMemoryCache.get(cacheKey)?.let { return V2DetailResult.Found(it) }
        // Fix 4: the Room layer under the memory cache — a repeat open
        // after a process death answers from disk while the row is fresh
        // (10 min), and a stale row answers at once while a background
        // refresh re-asks. Only a Found detail is ever stored, so a
        // transient failure or an unavailable title leaves the cache
        // alone, exactly like the memory layer.
        val roomKey = detailRoomKey(cacheKey)
        apiResponseCache.getFresh(roomKey, DETAIL_MEMORY_CACHE_TTL_MS, PostDetail::class.java)?.let { detail ->
            detailMemoryCache.put(cacheKey, detail)
            return V2DetailResult.Found(detail)
        }
        apiResponseCache.getStale(roomKey, PostDetail::class.java)?.let { stale ->
            detailMemoryCache.put(cacheKey, stale)
            launchBackgroundRefresh(roomKey) {
                val result = try {
                    fetchWorkDetailV2Network(workId, audioKey)
                } catch (ex: CancellationException) {
                    throw ex
                } catch (_: Exception) {
                    null
                }
                (result as? V2DetailResult.Found)?.detail?.let { apiResponseCache.put(roomKey, it) }
            }
            return V2DetailResult.Found(stale)
        }
        val result = fetchWorkDetailV2Network(workId, audioKey)
        (result as? V2DetailResult.Found)?.detail?.let { detail ->
            detailMemoryCache.put(cacheKey, detail)
            apiResponseCache.put(roomKey, detail)
        }
        return result
    }

    /**
     * The network half of [fetchWorkDetailV2]: the v2 detail round-trip
     * plus the `work_ref` bridge, with the transient-vs-unavailable
     * contract the KDoc above spells out. No cache reads or writes here
     * — the caller owns those, so a background refresh re-asks the
     * network instead of re-serving the stale row it is supposed to
     * replace.
     */
    private suspend fun fetchWorkDetailV2Network(
        workId: Long,
        audioKey: String?,
    ): V2DetailResult {
        val response = try {
            apiProvider.current().getWorkDetail(workId)
        } catch (ex: CancellationException) {
            // A cancelled load is not a failed load: rethrow so the
            // coroutine ends cancelled instead of painting an error over a
            // screen the viewer already left (Session 155/156).
            throw ex
        } catch (ex: java.util.concurrent.CancellationException) {
            // The java.util sibling is not the coroutines one — it extends
            // IllegalStateException too, so without this line it would fall
            // through to the not-ready branch below and a cancelled load
            // would answer null and retry instead of aborting (Session 156
            // parent fixup).
            throw ex
        } catch (ex: HttpException) {
            return if (ex.code() == 404) {
                V2DetailResult.Unavailable
            } else {
                V2DetailResult.TransientFailure(ex)
            }
        } catch (ex: IOException) {
            return V2DetailResult.TransientFailure(ex)
        } catch (_: IllegalStateException) {
            // Session 155 (S2): the provider throwing "Connect to a catalog
            // server first" is a first-call readiness failure, not a server
            // refusal — the server IS configured (the brand default), and a
            // re-call succeeds. Null so the caller's null-retry re-asks
            // instead of hard-failing the first tap.
            return V2DetailResult.Unavailable
        } catch (_: RuntimeException) {
            // Session 157 (S4): a provider or client-build failure that is
            // not the not-ready error — a bad address, a client build that
            // throws — is still a failure to ask, not a server refusal. The
            // S4 first tap died with no request on the wire and the hard
            // "Failed to load details" error because this failure escaped
            // the catches above; null so the caller's null-retry re-asks
            // instead of hard-failing the first tap. A dead socket still
            // throws (IOException is not a RuntimeException), so the caller
            // can still tell a refusal from a failure to ask.
            return V2DetailResult.Unavailable
        } catch (ex: Exception) {
            // Session 158 (S5): the last failure-to-ask class — a CHECKED
            // exception the catches above do not name (a TimeoutException,
            // a CertificateException from the TLS stack, any other checked
            // throw from a library on this path). It is still a failure to
            // ask, not a server refusal: null so the caller's null-retry
            // re-asks. The class is logged because the S5 Tarzan thrower
            // was never identified from code alone — the next device run
            // names it here instead of failing silently. HttpException,
            // IOException and RuntimeException are already caught above,
            // so only a checked non-IO throw lands here.
            Log.w("CatalogRepository", "detail ask failed without a request: ${ex::class.java.simpleName}: ${ex.message}")
            return V2DetailResult.Unavailable
        }
        if (!response.ok) return V2DetailResult.Unavailable
        val baseUrl = try {
            apiProvider.currentBaseUrl()
        } catch (ex: CancellationException) {
            throw ex
        } catch (ex: java.util.concurrent.CancellationException) {
            throw ex
        } catch (_: Exception) {
            // Batch B detail regression (2026-11-14): this used to catch only
            // IllegalStateException, so a DataStore read failure (IOException)
            // or a malformed stored URL (IllegalArgumentException from
            // normalizeServerUrl) escaped AFTER a successful detail response
            // and painted the hard "Failed to load details" error over a load
            // that had worked — the API answered 200 and the work_ref bridge
            // never even ran, because it sits after this read. A base URL the
            // detail cannot name is a failure to ask, like the catches above:
            // null so the caller's null-retry re-asks instead of hard-failing
            // the tap. (Cancellation is rethrown, never swallowed into null.)
            return V2DetailResult.Unavailable
        }
        var v1PostId = 0
        var castNames: String? = null
        var seasonArtwork: List<SeasonArtwork> = emptyList()
        // Fix 7 (detail v2, 3 calls -> 1, Dec 2026): the v2 detail now
        // embeds the v1 bridge (`v1_post_id`, `cast_names`,
        // `season_artwork`) — one call instead of three. Use it when the
        // server sent it; the `work_ref` bridge below stays as the
        // fallback for old servers and works with no folded post.
        // NOTE: skipping the bridge also skips the `warm=1` multi-band
        // warm the v1 detail call used to trigger. The top-link playV2
        // pre-resolve in DetailViewModel still warms the link that
        // matters for autoplay on every detail open; a first press on a
        // non-auto band may pay a cold resolve, exactly as it does today
        // when the bridge fails.
        val embeddedPostId = response.v1PostId?.takeIf { it > 0 } ?: 0
        if (embeddedPostId > 0) {
            v1PostId = embeddedPostId
            castNames = response.castNames
            seasonArtwork = response.seasonArtwork.map { it.toSeasonArtwork() }
            // Revyl 3424: restore the detail-open warm the embedded
            // bridge skipped. playV2 pre-resolve is DB-only ranking and
            // never banks a file URL; warm=1 resolves tiers server-side
            // in parallel so Play presses a banked copy. Background,
            // silent on failure, never holds the detail.
            refreshScope.launch {
                runCatching {
                    apiProvider.current().getPostDetail(embeddedPostId, warm = "1", audio = audioKey)
                }
            }
        } else {
            val workRef = response.work?.workRef
            if (!workRef.isNullOrBlank()) {
                runCatching {
                    val post = apiProvider.current().getPosts(workRef = workRef, page = 1, limit = 1)
                        .results.firstOrNull()
                    if (post != null && post.id > 0) {
                        v1PostId = post.id
                        // Warm the auto tier too: a v2 title's Play press pays
                        // the same live resolve, and this is the only v1 detail
                        // call on this path. Audio rides along now (Gap A2
                        // follow-up): without it the warmed auto tier could be a
                        // different audio than the ladder Play presses. The tiers
                        // from this call are never shown, only cast + season art.
                        val detail = apiProvider.current().getPostDetail(
                            post.id,
                            warm = "1",
                            audio = audioKey,
                        )
                        if (detail.success && detail.data != null) {
                            castNames = detail.data.castNames
                            seasonArtwork = detail.data.seasonArtwork
                        }
                    }
                }
            }
        }
        // toPostDetail answers null when the v2 response carries no work —
        // a 200 that cannot become a detail is unavailable, not a crash.
        val detail = response.toPostDetail(baseUrl, v1PostId, castNames, seasonArtwork)
            ?: return V2DetailResult.Unavailable
        indexDetail(detail)
        return V2DetailResult.Found(detail)
    }

    /**
     * GET /api/v2/resolve/{handle} with `redirect=0` (Phase 7, M3): the
     * re-resolved link's measured facts. Null on any failure; the caller keeps
     * the v1 redirector metadata it already has. The echoed `stream_id` is the
     * v1-stream handle for the same link.
     */
    suspend fun resolveV2(handle: String): StreamResponse? {
        if (handle.isBlank()) return null
        val response = try {
            apiProvider.current().resolveV2(handle, redirect = "0")
        } catch (_: HttpException) {
            return null
        } catch (_: IOException) {
            return null
        }
        if (!response.ok) return null
        return StreamResponse(
            success = true,
            streamHandle = response.streamId,
            kind = response.kind,
            mimeType = response.mimeType,
            fileSizeBytes = response.fileSizeBytes,
            resumable = response.resumable,
            expiresIn = response.expiresIn,
            refreshed = response.refreshed,
            decrypt = response.decrypt,
            decryptNodeId = response.decryptNodeId,
            decryptKey = response.decryptKey,
        )
    }

    /**
     * Ask OUR OWN redirector about one opaque handle (`redirect=0`): metadata only, never a
     * location. Not needed to play — Media3 follows the 302 — only to learn resumability.
     *
     * Session 153: the call carries the viewer's sync key when signed in, so a
     * gated handle warms as the account that will press it instead of 402ing
     * anonymously and banking nothing. Same pattern as [playV2] below; the
     * key rides a metadata-only call, so no redirect ever carries it onward.
     */
    suspend fun resolveStream(streamId: String): StreamResponse {
        val authorization = runCatching {
            bearerHeader(settingsRepository.syncKey.first())
        }.getOrNull()
        return apiProvider.current().resolveStream(streamId, redirect = "0", authorization = authorization)
    }

    /**
     * POST /api/v2/play for one print (plan §5 step 13): the server's own ranked
     * bundle, with the coverage the v1 detail never serves. Returns null on ANY
     * failure — a 403, a 404 for a target the
     * server cannot see, a dead socket, a print with nothing playable — because the
     * caller falls back to the client-side ladder it already has, and a Play tap
     * that used to work must never turn into an error for a call that is only an
     * upgrade. A ceiling on the wait is the caller's job, not this one's.
     */
    suspend fun playV2(releaseId: Int, prefer: String? = null, legacyReleaseId: Boolean = true): V2PlayResult? {
        // Session 123: the call carries the viewer's sync key when signed in,
        // so the server's quality-gate mint refusal can exempt a VIP caller.
        // A guest sends no header at all. The key is read here, not passed
        // in, because every caller would otherwise have to thread it through.
        val authorization = runCatching {
            bearerHeader(settingsRepository.syncKey.first())
        }.getOrNull()
        val response = try {
            apiProvider.current().play(
                WirePlayRequest(
                    releaseId = releaseId,
                    prefer = prefer ?: "quality",
                    // Salaar (2026-11-12): a v2 detail's print id is a cat id,
                    // and the server must not translate it through the legacy
                    // map. The caller names the universe; the default stays
                    // legacy, for the v1 detail that hands those out.
                    legacyReleaseId = legacyReleaseId,
                    // This client decrypts aes-ctr copies on-device, so the
                    // server may rank such a copy as the winner for it.
                    megaDecrypt = true,
                ),
                authorization = authorization,
            )
        } catch (_: HttpException) {
            return null
        } catch (_: IOException) {
            return null
        }
        if (!response.playable) return null
        // Hybrid recipe engine (10 Dec 2026): a recipe-only answer has no
        // stream candidates — the file URL is minted at play time — so an
        // empty candidate list is only a dead print when there are no
        // recipes either. The caller falls back to the client-side ladder
        // in both cases, exactly as before.
        if (response.streamCandidates.isEmpty() && response.recipes.isEmpty()) return null
        val baseUrl = try {
            apiProvider.currentBaseUrl()
        } catch (ex: CancellationException) {
            throw ex
        } catch (ex: java.util.concurrent.CancellationException) {
            throw ex
        } catch (_: Exception) {
            // Same Batch B detail-regression hole as getWorkDetailV2 above: a
            // DataStore read failure or malformed stored URL here must degrade
            // to null, never escape past a response that already succeeded.
            return null
        }
        val coverage = response.coverage?.toPlayerCoverage() ?: Coverage()
        val segments = response.segments.mapNotNull { it.toMediaSegment() }
        return V2PlayResult(bundle = response.toDomain(baseUrl), coverage = coverage,
                            segments = segments,
                            recipes = response.recipes,
                            serverTimeSeconds = response.serverTime,
                            reportEndpoint = response.reportEndpoint,
                            recommendedRecipeId = response.recommendedRecipeId,
                            releaseId = response.releaseId,
                            band = response.tiers.firstOrNull()?.label ?: response.printLabel)
    }

    /**
     * POST /api/v2/download/prepare for one print (Dec 2026, verified-only
     * downloads): the server's own verified-quality list for the release.
     * Returns null on ANY failure — a 403, a 404, a dead socket — because the
     * caller treats a failed prepare as "no verified copy", never as a reason
     * to show the viewer an error. An `ok` answer with an empty list is NOT
     * null: it is the honest "nothing verified", and the caller disables the
     * button on it. A ceiling on the wait is the caller's job, not this one's.
     */
    suspend fun prepareDownload(releaseId: Int, legacyReleaseId: Boolean): DownloadPrepareResponse? {
        // Session 123: the call carries the viewer's sync key when signed in,
        // so the server's quality-gate mint refusal can exempt a VIP caller.
        // A guest sends no header at all. The key is read here, not passed
        // in, because every caller would otherwise have to thread it through.
        val authorization = runCatching {
            bearerHeader(settingsRepository.syncKey.first())
        }.getOrNull()
        return try {
            apiProvider.current().prepareDownload(
                DownloadPrepareRequest(
                    releaseId = releaseId,
                    legacyReleaseId = legacyReleaseId,
                ),
                authorization = authorization,
            )
        } catch (_: HttpException) {
            null
        } catch (_: IOException) {
            null
        }
    }

    /**
     * POST /api/v2/links/{handle}/report — one playback fact about one link
     * (Session 123). Best-effort by design: true only when the server recorded
     * it; ANY failure (a 403, a dead socket,
     * a 400 for a stale handle) answers false and is dropped silently, because
     * a report must never interrupt playback or show the viewer an error.
     * `handle` is our own opaque handle — never a raw row id.
     */
    suspend fun reportLink(handle: String, event: String, latencyMs: Int? = null, error: String? = null, failureClass: String? = null): Boolean {
        if (handle.isBlank()) return false
        // 3 Dec 2026 (inventory 1-21): "local" is the literal streamId a
        // local file's rendition carries, not a server handle — it can
        // never be reported, so refuse it here as well as at the call site.
        if (handle == "local") return false
        return try {
            val response = apiProvider.current().reportLink(
                handle = handle,
                body = LinkReportRequest(event = event, latencyMs = latencyMs, error = error, failureClass = failureClass),
            )
            response.recorded
        } catch (_: HttpException) {
            false
        } catch (_: IOException) {
            false
        }
    }

    /**
     * POST /api/v2/episodes/{episodeId}/offset — a learned pack offset
     * (Session 123). Best-effort like [reportLink]: false on any failure, and
     * the local learned offset stays in place either way.
     */
    suspend fun reportEpisodeOffset(
        episodeId: Int,
        offsetSeconds: Int,
        chapterTitle: String? = null,
        releaseLabel: String? = null,
    ): Boolean {
        return try {
            val response = apiProvider.current().reportEpisodeOffset(
                episodeId = episodeId,
                body = EpisodeOffsetRequest(
                    offsetSeconds = offsetSeconds,
                    chapterTitle = chapterTitle,
                    releaseLabel = releaseLabel,
                ),
            )
            response.recorded
        } catch (_: HttpException) {
            false
        } catch (_: IOException) {
            false
        }
    }

    /**
     * POST /api/v1/contact: one message for the operator's inbox. True only
     * when the server stored it — a 400 (bad category, empty body), a 403,
     * a 503 when the inbox is not wired,
     * or a dead socket all answer false, because the form keeps the text and
     * says "try again" instead of pretending the message went through.
     */
    suspend fun submitContact(
        category: String,
        subject: String,
        body: String,
        accountHint: String?,
    ): Boolean {
        return try {
            apiProvider.current().submitContact(
                ContactRequest(category, subject, body, accountHint),
            ).success
        } catch (_: HttpException) {
            false
        } catch (_: IOException) {
            false
        }
    }

    /**
     * Ask the detail route about one id purely to learn whether it still answers, and report the
     * answer as PRIMITIVES rather than as a verdict. The verdict is `viewmodel/AdultPolicy`'s to
     * make, in one place, so a revalidation pass and a render filter can never disagree about what
     * a 404 meant; this method's job is only to not lose the distinction between "refused",
     * "served" and "I could not ask".
     *
     * That third case is the reason this exists as its own call instead of reusing
     * [getPostDetail]: that one throws an HTTP refusal and rethrows a dead
     * socket (DT-8, Dec 2026), which is correct for a screen and fatal for
     * a compliance ledger — an outage that wrote refusals would empty My
     * List on a plane flight. This method reports the answer as
     * primitives and lets AdultPolicy make the verdict.
     */
    suspend fun probePost(postId: Int): DetailProbe = try {
        val response = apiProvider.current().getPostDetail(postId)
        DetailProbe(httpStatus = HTTP_OK, bodyClaimsSuccess = response.success, noAnswer = false)
    } catch (e: HttpException) {
        // A refusal carries no parsed body here: `getPostDetail` is typed to the success shape, so
        // Retrofit throws before `{"success": false}` is ever read. The status is the fact.
        DetailProbe(httpStatus = e.code(), bodyClaimsSuccess = null, noAnswer = false)
    } catch (_: IOException) {
        DetailProbe(httpStatus = null, bodyClaimsSuccess = null, noAnswer = true)
    } catch (_: IllegalStateException) {
        // No server configured yet — ApiProvider refuses before it builds a request.
        DetailProbe(httpStatus = null, bodyClaimsSuccess = null, noAnswer = true)
    }

    /** Live VIP prices and payment handles; never cached here, the server sets its own max-age. */
    suspend fun getRemoteConfig(): VipRemoteConfig = apiProvider.current().getRemoteConfig()

    companion object {
        private const val HTTP_OK = 200

        /** F9 (Batch B): the in-memory post cache's cap — see [CatalogRepository.cachePosts]. */
        private const val POST_CACHE_MAX = 500
    }
}

/**
 * What one `GET /api/v1/posts/{id}` round-trip established, before anyone decided what to do
 * about it. `httpStatus` and `noAnswer` are mutually exclusive by construction: an answer always
 * has a status, and the absence of one is spelled [noAnswer] rather than a made-up code — a reader
 * that inferred "no status means gone" would hide a viewer's library on a timeout.
 */
data class DetailProbe(
    val httpStatus: Int?,
    val bodyClaimsSuccess: Boolean?,
    val noAnswer: Boolean,
)

/**
 * What POST /api/v2/play hands back, as the app uses it: the server-ranked bundle plus
 * the print's coverage (the chapter data) plus the Skip Intro / Skip Recap windows
 * (MX #4) for the episode being played. The three ride together because they all
 * belong to the bundle's print, not to any one rung — the detail screen stages all
 * three under the winner's handle, and the player reads them back from the same place.
 */
data class V2PlayResult(
    val bundle: PlayBundle,
    val coverage: Coverage,
    /** Skip windows for this play, in file coordinates; empty when nothing is stored. */
    val segments: List<MediaSegment> = emptyList(),
    /**
     * Hybrid recipe engine (10 Dec 2026): ranked mint recipes for the
     * requested band, when the server served them. Empty on the
     * candidate path — the bundle above is then the whole answer. The
     * recipes are data, never executed here: the caller mints at Play
     * time (the mint TTL is short) and the pre-resolve path only carries
     * them along.
     */
    val recipes: List<WireRecipe> = emptyList(),
    /** Server unix seconds from /play — the recipe staleness clock. */
    val serverTimeSeconds: Long? = null,
    /** Report endpoint from /play, or the default when absent. */
    val reportEndpoint: String? = null,
    val recommendedRecipeId: String? = null,
    val releaseId: Long? = null,
    val band: String? = null,
) {
    /** The ranked recipe plan for this play, or null when there are no recipes. */
    fun recipePlan(): RecipePlan? {
        if (recipes.isEmpty()) return null
        return RecipePlan(
            recipes = recipes,
            releaseId = releaseId,
            band = band,
            serverTimeSeconds = serverTimeSeconds,
            reportEndpoint = reportEndpoint,
            recommendedRecipeId = recommendedRecipeId,
        )
    }
}

/**
 * One page of a v2 list (Phase 7, M1): the mapped rows plus the keyset cursor
 * for the next page. `hasMore` is the server's own answer; a null cursor with
 * `hasMore` true means the server withheld the cursor and the caller must stop.
 */
data class V2BrowsePage(
    val posts: List<Post>,
    val nextCursor: String?,
    val hasMore: Boolean,
    /** The server's rough total for this query, or null when it did not say. */
    val totalEstimate: Int? = null,
    /** True when the server capped the total: the real total is larger than totalEstimate. */
    val totalCapped: Boolean = false,
)

/** Outcome of [CatalogRepository.fetchWorkDetailV2], distinguishing transient failure from 404/unavailable. */
sealed interface V2DetailResult {
    data class Found(val detail: PostDetail) : V2DetailResult
    data object Unavailable : V2DetailResult
    data class TransientFailure(val error: Exception) : V2DetailResult
}

/**
 * Feel-instant S3c: one list row as one index row. The title is the
 * display title — the words the viewer actually reads — and the popularity
 * is the coverage ranking the sort already uses (releases + sources), so
 * the index orders the way "Most versions" does. Null when the row has no
 * readable title: a titleless row is unsearchable, and indexing it would
 * only ever answer a blank query.
 */
internal fun Post.toCatalogFtsEntry(): CatalogFtsEntity? {
    val title = displayTitle.takeIf { it.isNotBlank() } ?: return null
    return CatalogFtsEntity(
        title = title,
        year = year,
        type = contentType,
        posterUrl = posterUrl,
        popularity = (releaseCount ?: 0) + (sourceCount ?: 0),
    )
}

/**
 * Feel-instant S3c: one detail as one index row — the deep-link path that
 * never passed through a list. A detail carries no release/source counts,
 * so its popularity is its release total (the capped list's size when the
 * server truncated it); a title with no releases still indexes, at zero.
 */
internal fun PostDetail.toCatalogFtsEntry(): CatalogFtsEntity? {
    val title = displayTitle.takeIf { it.isNotBlank() } ?: return null
    return CatalogFtsEntity(
        title = title,
        year = year,
        type = contentType,
        posterUrl = posterUrl,
        popularity = totalReleases,
    )
}
