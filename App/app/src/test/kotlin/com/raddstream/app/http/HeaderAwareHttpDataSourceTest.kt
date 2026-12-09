package com.raddstream.app.http

import android.net.Uri
import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.TransferListener
import com.raddstream.app.player.PlaybackInfo
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * G1 (9 Dec 2026): the Media3 half — headers declared on a
 * [PlaybackInfo] must reach the DataSource's request properties on
 * every open, ride onto segment requests through the same instance,
 * and never ride a loopback address.
 */
@OptIn(UnstableApi::class)
class HeaderAwareHttpDataSourceTest {

    /** A recording HttpDataSource: no network, just the properties it was asked to send. */
    private class RecordingDataSource(
        private val responseHeadersMap: Map<String, List<String>> = emptyMap(),
    ) : HttpDataSource {
        val properties = LinkedHashMap<String, String>()
        var openedUris = ArrayList<String>()
        private val responseCodeValue: Int = 200

        override fun open(dataSpec: DataSpec): Long {
            openedUris += dataSpec.uri.toString()
            return 0L
        }

        override fun read(buffer: ByteArray, offset: Int, length: Int): Int =
            C.RESULT_END_OF_INPUT

        override fun close() = Unit

        override fun getUri(): Uri? = openedUris.lastOrNull()?.let { Uri.parse(it) }

        override fun addTransferListener(transferListener: TransferListener) = Unit

        override fun setRequestProperty(name: String, value: String) {
            properties[name] = value
        }

        override fun clearRequestProperty(name: String) {
            properties.remove(name)
        }

        override fun clearAllRequestProperties() {
            properties.clear()
        }

        override fun getResponseHeaders(): Map<String, List<String>> = responseHeadersMap

        override fun getResponseCode(): Int = responseCodeValue
    }

    private fun factoryFor(
        playbackInfo: PlaybackInfo,
        delegate: RecordingDataSource = RecordingDataSource(),
        cookieSession: CookieSessionStore = CookieSessionStore(nowMillis = { 1_000L }),
    ): Pair<HeaderAwareHttpDataSourceFactory, RecordingDataSource> {
        val factory = HeaderAwareHttpDataSourceFactory(
            delegate = object : HttpDataSource.Factory {
                override fun createDataSource(): HttpDataSource = delegate
                override fun setDefaultRequestProperties(
                    defaultRequestProperties: Map<String, String>,
                ): HttpDataSource.Factory = this
            },
            // The player shape: the resolver reads the rendition's own
            // headers, for any URI — one rendition plays at a time.
            resolver = { playbackInfo.httpHeaders },
            cookieSession = cookieSession,
        )
        return factory to delegate
    }

    private fun dataSpec(url: String): DataSpec = DataSpec(Uri.parse(url))

    @Test
    fun `headers from PlaybackInfo reach the DataSource request properties`() {
        val info = PlaybackInfo(
            httpHeaders = mapOf(
                "Referer" to "https://example.com/",
                "Origin" to "https://example.com",
            ),
        )
        val (factory, delegate) = factoryFor(info)
        factory.createDataSource().open(dataSpec("https://raddstream.example/api/v1/stream?id=h1"))
        assertEquals("https://example.com/", delegate.properties["Referer"])
        assertEquals("https://example.com", delegate.properties["Origin"])
    }

    @Test
    fun `headers stick onto the next open of the same instance for segments`() {
        val info = PlaybackInfo(httpHeaders = mapOf("Referer" to "https://example.com/"))
        val (factory, delegate) = factoryFor(info)
        val source = factory.createDataSource()
        source.open(dataSpec("https://raddstream.example/api/v1/stream?id=h1"))
        // A segment's URI is an upstream address the registry could never
        // have named — but the same instance already served the manifest,
        // so the manifest's headers ride it.
        source.open(dataSpec("https://cdn.example/seg_000.ts"))
        assertEquals("https://example.com/", delegate.properties["Referer"])
    }

    @Test
    fun `a fresh instance without headers sends none`() {
        val info = PlaybackInfo(httpHeaders = emptyMap())
        val (factory, delegate) = factoryFor(info)
        factory.createDataSource().open(dataSpec("https://raddstream.example/api/v1/stream?id=h1"))
        assertTrue(delegate.properties.isEmpty())
    }

    @Test
    fun `forbidden headers never reach the request`() {
        val info = PlaybackInfo(
            httpHeaders = mapOf("Host" to "upstream.example", "Referer" to "https://example.com/"),
        )
        val (factory, delegate) = factoryFor(info)
        factory.createDataSource().open(dataSpec("https://raddstream.example/api/v1/stream?id=h1"))
        assertNull(delegate.properties["Host"])
        assertEquals("https://example.com/", delegate.properties["Referer"])
    }

    @Test
    fun `a session cookie is injected only when the stream carries none`() {
        val session = CookieSessionStore(nowMillis = { 1_000L })
        session.storeFromSetCookie("https://cdn.example/", listOf("sess=abc; Max-Age=3600"))
        val withOwn = PlaybackInfo(httpHeaders = mapOf("Cookie" to "mine=1"))
        val (factoryOwn, delegateOwn) = factoryFor(withOwn, cookieSession = session)
        factoryOwn.createDataSource().open(dataSpec("https://cdn.example/seg_000.ts"))
        assertEquals("mine=1", delegateOwn.properties["Cookie"])

        val withoutOwn = PlaybackInfo(httpHeaders = mapOf("Referer" to "https://example.com/"))
        val (factory, delegate) = factoryFor(withoutOwn, cookieSession = session)
        factory.createDataSource().open(dataSpec("https://cdn.example/seg_000.ts"))
        assertEquals("sess=abc", delegate.properties["Cookie"])
    }

    @Test
    fun `a Set-Cookie on the response is harvested into the session`() {
        val session = CookieSessionStore(nowMillis = { 1_000L })
        val delegate = RecordingDataSource(
            responseHeadersMap = mapOf("Set-Cookie" to listOf("sess=harvested; Max-Age=3600")),
        )
        val (factory, _) = factoryFor(
            PlaybackInfo(httpHeaders = mapOf("Referer" to "https://example.com/")),
            delegate = delegate,
            cookieSession = session,
        )
        factory.createDataSource().open(dataSpec("https://cdn.example/manifest.m3u8"))
        assertEquals("sess=harvested", session.cookiesFor("https://cdn.example/seg_000.ts"))
    }

    @Test
    fun `no per-link header rides a loopback address`() {
        val info = PlaybackInfo(httpHeaders = mapOf("Referer" to "https://example.com/"))
        val (factory, delegate) = factoryFor(info)
        factory.createDataSource().open(dataSpec("http://127.0.0.1:8899/file.mp4"))
        assertTrue(delegate.properties.isEmpty())
    }

    @Test
    fun `the registry resolves per manifest URL for parallel keeps`() {
        UrlHeaderRegistry.shared.clear()
        UrlHeaderRegistry.shared.register(
            "https://raddstream.example/api/v1/stream?id=keep1",
            mapOf("Referer" to "https://one.example/"),
        )
        UrlHeaderRegistry.shared.register(
            "https://raddstream.example/api/v1/stream?id=keep2",
            mapOf("Referer" to "https://two.example/"),
        )
        val delegate = RecordingDataSource()
        val factory = HeaderAwareHttpDataSourceFactory(
            delegate = object : HttpDataSource.Factory {
                override fun createDataSource(): HttpDataSource = delegate
                override fun setDefaultRequestProperties(
                    defaultRequestProperties: Map<String, String>,
                ): HttpDataSource.Factory = this
            },
            resolver = { uri -> UrlHeaderRegistry.shared.resolve(uri.toString()) },
            cookieSession = CookieSessionStore(nowMillis = { 1_000L }),
        )
        factory.createDataSource()
            .open(dataSpec("https://raddstream.example/api/v1/stream?id=keep2"))
        assertEquals("https://two.example/", delegate.properties["Referer"])
        UrlHeaderRegistry.shared.clear()
    }
}
