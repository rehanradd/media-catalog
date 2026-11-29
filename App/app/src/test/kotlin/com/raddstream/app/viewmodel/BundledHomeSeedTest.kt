package com.raddstream.app.viewmodel

import com.raddstream.app.images.ArtUrlPolicy
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Bundled Home seed (Nov 2026): the first-open Home shipped in the APK.
 * The loader degrades to nothing on any bad input, and the committed seed
 * file itself is pinned here: every row must be a real catalog row
 * (negative v2 id sentinel + work id), every poster must be a bundled
 * asset file that actually exists, and no two rows may share one poster
 * (the T5 shared-image class).
 */
class BundledHomeSeedTest {

    private val fixture = """
        {
          "updatedAtMs": 1764360000000,
          "sections": [
            {
              "key": "recent", "title": "Recently added", "type": null,
              "sort": null, "relatedWorkId": null, "industry": null,
              "items": [
                {"id": -3831, "workId": 3831, "title": "The Runner",
                 "clean_title": "The Runner", "display_title": "The Runner",
                 "year": 2026, "content_type": "movie",
                 "poster_url": "file:///android_asset/bundled_posters/p3831.webp",
                 "backdrop_urls": "[\"file:///android_asset/bundled_posters/b3831.webp\"]",
                 "genres": "Action, Thriller", "industry": "Hollywood",
                 "language": "English", "release_count": 110,
                 "work_ref": "gQAPsqIZYTeW_R079shnj8cI5WnKPQ"}
              ]
            }
          ]
        }
    """.trimIndent()

    @Test
    fun `load returns null for missing blank or corrupt input`() {
        assertNull(BundledHomeSeed.load { null })
        assertNull(BundledHomeSeed.load { "" })
        assertNull(BundledHomeSeed.load { "   " })
        assertNull(BundledHomeSeed.load { "{not json" })
        assertNull(BundledHomeSeed.load { throw IllegalStateException("no assets") })
    }

    @Test
    fun `load decodes a valid seed payload`() {
        val payload = BundledHomeSeed.load { fixture }

        assertNotNull(payload)
        assertEquals(1, payload?.sections?.size)
        val post = payload?.sections?.single()?.items?.single()
        assertEquals(-3831, post?.id)
        assertEquals(3831L, post?.workId)
        assertEquals("The Runner", post?.title)
        assertEquals("The Runner", post?.displayTitle)
        assertEquals(2026, post?.year)
        assertEquals("file:///android_asset/bundled_posters/p3831.webp", post?.posterUrl)
        assertEquals(
            listOf("file:///android_asset/bundled_posters/b3831.webp"),
            post?.backdropList,
        )
    }

    @Test
    fun `restored seed sections are seeded and not loading`() {
        val payload = BundledHomeSeed.load { fixture }!!
        val restored = restoreSeedSections(payload)

        assertEquals(listOf("recent"), restored.map { it.key })
        assertTrue(restored.single().seeded)
        assertFalse(restored.single().loading)
    }

    /**
     * The committed seed file, read from the module tree the same way the
     * generator wrote it: unit tests run with the module dir as the working
     * directory, with the project root as the fallback. A missing file fails
     * loudly — a seed that is not in the tree is a build that ships
     * skeletons, and that must never pass silently.
     */
    private fun committedSeedFile(): File {
        val candidates = listOf(
            File("src/main/assets/bundled_home.json"),
            File("app/src/main/assets/bundled_home.json"),
        )
        return candidates.firstOrNull { it.isFile }
            ?: error(
                "bundled_home.json not found under the working directory " +
                    "${System.getProperty("user.dir")}; tried $candidates",
            )
    }

    @Test
    fun `the committed seed file is real catalog rows with real bundled art`() {
        val seedFile = committedSeedFile()
        val assetsDir = seedFile.parentFile
        val payload = BundledHomeSeed.load { seedFile.readText() }
            ?: error("bundled_home.json did not decode: $seedFile")
        assertTrue(payload.updatedAtMs > 0)
        assertEquals(
            listOf("recent", "movie", "series", "season", "most_sources"),
            payload.sections.map { it.key },
        )

        val posts = payload.sections.flatMap { it.items }
        assertTrue(posts.size >= 40)
        val workIds = posts.mapNotNull { it.workId }
        // The same work may ride two rails; what must never repeat is the
        // work itself under two ids, or one poster under two works.
        assertTrue(workIds.distinct().size >= 25)

        val posterByWork = mutableMapOf<Long, String>()
        posts.forEach { post ->
            // A real catalog row: the v2 negative-id sentinel plus the work
            // id it names, a title, and a sane year — never a stand-in.
            assertTrue(post.id < 0)
            assertNotNull(post.workId)
            assertTrue((post.workId ?: 0L) > 0L)
            assertTrue(post.title.isNotBlank())
            assertTrue((post.year ?: 0) in 1900..2100)
            // A bundled poster that exists on disk, not a URL that may 404.
            // Two different works must never share one poster (the T5
            // shared-image class); the same work on two rails keeps its own.
            val poster = post.posterUrl
            assertNotNull(poster)
            assertTrue(ArtUrlPolicy.isBundledAsset(poster))
            val previous = posterByWork.putIfAbsent(post.workId!!, poster!!)
            assertTrue(
                "work ${post.workId} maps to two posters: $previous and $poster",
                previous == null || previous == poster,
            )
            val posterFile = File(assetsDir, poster.removePrefix("file:///android_asset/"))
            assertTrue("missing bundled poster for ${post.title}: $posterFile", posterFile.isFile)
        }
        assertEquals(posterByWork.size, posterByWork.values.distinct().size)

        // The hero slides ride the first rail: each of its first six rows
        // must carry a bundled backdrop that exists on disk too.
        val hero = payload.sections.first().items.take(6)
        assertEquals(6, hero.size)
        hero.forEach { post ->
            val backdrop = post.backdropList.firstOrNull()
            assertNotNull("hero row ${post.title} has no backdrop", backdrop)
            assertTrue(ArtUrlPolicy.isBundledAsset(backdrop))
            val backdropFile = File(assetsDir, backdrop!!.removePrefix("file:///android_asset/"))
            assertTrue("missing bundled backdrop for ${post.title}: $backdropFile", backdropFile.isFile)
        }
    }
}
