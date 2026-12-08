package com.raddstream.app.repository

import android.content.Context
import androidx.room.Room
import androidx.test.core.app.ApplicationProvider
import com.raddstream.app.data.ServerSettingsRepository
import com.raddstream.app.data.local.AppDatabase
import com.raddstream.app.network.ApiProvider
import com.raddstream.app.network.RaddStreamApi
import com.raddstream.app.network.buildRaddGson
import com.raddstream.app.network.models.Post
import com.raddstream.app.network.models.PostDetail
import com.raddstream.app.network.models.PostDetailResponse
import com.raddstream.app.network.models.PostsResponse
import com.raddstream.app.network.models.WireBrowseItem
import com.raddstream.app.network.models.WireBrowseResponse
import com.raddstream.app.network.models.WireWorkDetailResponse
import java.lang.reflect.Proxy
import kotlin.coroutines.Continuation
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner

/**
 * Fix 4 (API response caching, Dec 2026): the repository's list and
 * detail routes, driven through the REAL `CatalogRepository` with a
 * fake transport — the same proxy pattern as
 * [CatalogDetailMemoryCacheTest], plus a call counter on each route so
 * a repeat visit can prove it cost zero API calls. The fake answers
 * `currentBaseUrl()` with a fixed URL, the way the real provider does
 * once its in-memory URL is populated after the first call — the cache
 * key names the server, so the key must be stable across the calls in
 * one test.
 *
 * x86_64-only like every Robolectric suite (see the arm64 exclusion in
 * `app/build.gradle.kts`).
 */
@RunWith(RobolectricTestRunner::class)
class CatalogListCacheTest {

    private lateinit var db: AppDatabase

    @Before
    fun setUp() {
        val context = ApplicationProvider.getApplicationContext<Context>()
        db = Room.inMemoryDatabaseBuilder(context, AppDatabase::class.java)
            .allowMainThreadQueries()
            .build()
    }

    @After
    fun tearDown() {
        db.close()
    }

    private class FakeApiProvider(
        settingsRepository: ServerSettingsRepository,
        private val posts: List<Post> = emptyList(),
        private val browseOk: Boolean = true,
        private val postDetail: PostDetail? = null,
        private val workDetail: WireWorkDetailResponse? = null,
    ) : ApiProvider(settingsRepository) {
        var postsCalls = 0
        var trendingCalls = 0
        var relatedCalls = 0
        var browseCalls = 0
        var searchCalls = 0
        var postDetailCalls = 0
        var workDetailCalls = 0

        override suspend fun currentBaseUrl(): String = "https://raddstream.duckdns.org"

        override suspend fun current(): RaddStreamApi {
            @Suppress("UNCHECKED_CAST")
            return Proxy.newProxyInstance(
                javaClass.classLoader,
                arrayOf(RaddStreamApi::class.java),
            ) { _, method, args ->
                val continuation = args!!.last() as Continuation<Any?>
                when (method.name) {
                    "getPosts" -> {
                        postsCalls++
                        continuation.resume(PostsResponse(results = posts))
                    }
                    "getTrending" -> {
                        trendingCalls++
                        continuation.resume(PostsResponse(results = posts))
                    }
                    "getRelated" -> {
                        relatedCalls++
                        continuation.resume(PostsResponse(results = posts))
                    }
                    "browseWorks" -> {
                        browseCalls++
                        continuation.resume(
                            WireBrowseResponse(
                                ok = browseOk,
                                items = posts.map { post ->
                                    WireBrowseItem(
                                        id = post.workId ?: post.id.toLong(),
                                        workRef = post.workRef,
                                        title = post.title,
                                        year = post.year,
                                        workType = post.contentType,
                                    )
                                },
                            ),
                        )
                    }
                    "searchWorks" -> {
                        searchCalls++
                        continuation.resume(
                            WireBrowseResponse(
                                ok = browseOk,
                                items = posts.map { post ->
                                    WireBrowseItem(
                                        id = post.workId ?: post.id.toLong(),
                                        workRef = post.workRef,
                                        title = post.title,
                                        year = post.year,
                                        workType = post.contentType,
                                    )
                                },
                            ),
                        )
                    }
                    "getPostDetail" -> {
                        postDetailCalls++
                        continuation.resume(
                            PostDetailResponse(success = postDetail != null, data = postDetail),
                        )
                    }
                    "getWorkDetail" -> {
                        workDetailCalls++
                        continuation.resume(workDetail!!)
                    }
                    else -> continuation.resumeWithException(
                        UnsupportedOperationException("unused in this test: ${method.name}"),
                    )
                }
                COROUTINE_SUSPENDED
            } as RaddStreamApi
        }
    }

    private fun repositoryFor(
        posts: List<Post> = emptyList(),
        browseOk: Boolean = true,
        postDetail: PostDetail? = null,
        workDetail: WireWorkDetailResponse? = null,
    ): Pair<CatalogRepository, FakeApiProvider> {
        val context = ApplicationProvider.getApplicationContext<Context>()
        val settings = ServerSettingsRepository(context)
        runBlocking { settings.saveServerUrl("https://raddstream.duckdns.org") }
        val provider = FakeApiProvider(settings, posts, browseOk, postDetail, workDetail)
        return CatalogRepository(provider, settings, null, db.apiResponseCacheDao()) to provider
    }

    private fun loadResponse(name: String): WireWorkDetailResponse {
        val json = javaClass.classLoader!!.getResourceAsStream("v2detail/$name")!!
            .bufferedReader().readText()
        return buildRaddGson().fromJson(json, WireWorkDetailResponse::class.java)
    }

    @Test
    fun `a repeat v2 search costs zero API calls`() = runBlocking {
        val (repository, provider) = repositoryFor(
            posts = listOf(
                Post(id = -7, workId = 7, title = "Jawan", cleanTitle = "Jawan", year = 2023, contentType = "movie"),
            ),
        )
        val first = repository.searchWorksV2(query = "jawan")
        assertNotNull(first)
        assertEquals(listOf("Jawan"), first!!.posts.map { it.title })
        val second = repository.searchWorksV2(query = "jawan")
        assertNotNull(second)
        assertEquals(listOf("Jawan"), second!!.posts.map { it.title })
        assertEquals(1, provider.searchCalls)
    }

    @Test
    fun `a different search query re-asks the network`() = runBlocking {
        val (repository, provider) = repositoryFor(
            posts = listOf(
                Post(id = -7, workId = 7, title = "Jawan", cleanTitle = "Jawan", year = 2023, contentType = "movie"),
            ),
        )
        repository.searchWorksV2(query = "jawan")
        repository.searchWorksV2(query = "dune")
        assertEquals(2, provider.searchCalls)
    }

    @Test
    fun `a repeat v2 browse costs zero API calls`() = runBlocking {
        val (repository, provider) = repositoryFor(
            posts = listOf(
                Post(id = -7, workId = 7, title = "Jawan", cleanTitle = "Jawan", year = 2023, contentType = "movie"),
            ),
        )
        repository.browseWorksV2(type = "movie", sort = "trending")
        repository.browseWorksV2(type = "movie", sort = "trending")
        assertEquals(1, provider.browseCalls)
    }

    @Test
    fun `a repeat v1 search costs zero API calls`() = runBlocking {
        val (repository, provider) = repositoryFor(
            posts = listOf(
                Post(id = 101, title = "Jawan", cleanTitle = "Jawan", year = 2023, contentType = "movie"),
            ),
        )
        val first = repository.getPosts(query = "jawan")
        assertEquals(listOf("Jawan"), first.results.map { it.title })
        val second = repository.getPosts(query = "jawan")
        assertEquals(listOf("Jawan"), second.results.map { it.title })
        assertEquals(1, provider.postsCalls)
    }

    @Test
    fun `a repeat trending rail costs zero API calls`() = runBlocking {
        val (repository, provider) = repositoryFor(
            posts = listOf(
                Post(id = 101, title = "Jawan", cleanTitle = "Jawan", year = 2023, contentType = "movie"),
            ),
        )
        repository.getTrending()
        repository.getTrending()
        assertEquals(1, provider.trendingCalls)
    }

    @Test
    fun `a failed search is not cached`() = runBlocking {
        val (repository, provider) = repositoryFor(browseOk = false)
        assertNull(repository.searchWorksV2(query = "jawan"))
        assertNull(repository.searchWorksV2(query = "jawan"))
        assertEquals(2, provider.searchCalls)
    }

    @Test
    fun `a cached search survives a new repository (process death)`() = runBlocking {
        val (firstRepository, firstProvider) = repositoryFor(
            posts = listOf(
                Post(id = -7, workId = 7, title = "Jawan", cleanTitle = "Jawan", year = 2023, contentType = "movie"),
            ),
        )
        assertNotNull(firstRepository.searchWorksV2(query = "jawan"))
        assertEquals(1, firstProvider.searchCalls)
        // A new repository has an empty memory cache — exactly what a
        // process death leaves behind — and still answers from the Room
        // row the first repository wrote, with no second network call.
        val (secondRepository, secondProvider) = repositoryFor(
            posts = listOf(
                Post(id = -7, workId = 7, title = "Jawan", cleanTitle = "Jawan", year = 2023, contentType = "movie"),
            ),
        )
        val cached = secondRepository.searchWorksV2(query = "jawan")
        assertNotNull(cached)
        assertEquals(listOf("Jawan"), cached!!.posts.map { it.title })
        assertEquals(0, secondProvider.searchCalls)
    }

    @Test
    fun `a cached v1 detail survives a new repository (process death)`() = runBlocking {
        val detail = PostDetail(id = 42, title = "Jawan", cleanTitle = "Jawan", year = 2023)
        val (firstRepository, firstProvider) = repositoryFor(postDetail = detail)
        assertEquals("Jawan", firstRepository.getPostDetail(42)!!.title)
        assertEquals(1, firstProvider.postDetailCalls)
        val (secondRepository, secondProvider) = repositoryFor(postDetail = detail)
        assertEquals("Jawan", secondRepository.getPostDetail(42)!!.title)
        assertEquals(0, secondProvider.postDetailCalls)
    }

    @Test
    fun `a cached v2 detail survives a new repository (process death)`() = runBlocking {
        val (firstRepository, firstProvider) = repositoryFor(
            workDetail = loadResponse("work-7681-scarpetta.json"),
        )
        val first = firstRepository.getWorkDetailV2(7681)
        assertNotNull(first)
        assertEquals("Scarpetta", first!!.title)
        assertEquals(1, firstProvider.workDetailCalls)
        val (secondRepository, secondProvider) = repositoryFor(
            workDetail = loadResponse("work-7681-scarpetta.json"),
        )
        val second = secondRepository.getWorkDetailV2(7681)
        assertNotNull(second)
        assertEquals("Scarpetta", second!!.title)
        assertEquals(0, secondProvider.workDetailCalls)
    }
}
