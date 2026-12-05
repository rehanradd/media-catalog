package com.raddstream.app.network.models

import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * POST /api/v2/download/prepare wire shapes (Dec 2026, verified-only
 * downloads; App/AGENTS.md §13.7): one JSON deserialization test per new
 * data class. The fixture is the contract shape: `ok`, `release_id`, and
 * `qualities` — only the verified qualities, best-first, each with its
 * server filename, opaque handle, and measured size (null when the
 * server never measured one). An empty list on HTTP 200 with `ok` true
 * is "nothing verified", not an error.
 */
class DownloadPrepareWireTest {

    private val gson = Gson()

    private val responseJson = """
        {
          "ok": true,
          "release_id": 123,
          "qualities": [
            {"quality": "720p", "filename": "Daredevil Born Again S02 720p.mkv",
             "stream_id": "tok720", "size_bytes": 294036824},
            {"quality": "480p", "filename": "Daredevil Born Again S02 480p.mkv",
             "stream_id": "tok480", "size_bytes": null}
          ]
        }
        """.trimIndent()

    @Test
    fun `decodes the contract prepare response in server order`() {
        val response = gson.fromJson(responseJson, DownloadPrepareResponse::class.java)

        assertTrue(response.ok)
        assertEquals(123, response.releaseId)
        assertEquals(2, response.qualities.size)
        val best = response.qualities[0]
        assertEquals("720p", best.quality)
        assertEquals("Daredevil Born Again S02 720p.mkv", best.filename)
        assertEquals("tok720", best.streamId)
        assertEquals(294036824L, best.sizeBytes)
        val second = response.qualities[1]
        assertEquals("480p", second.quality)
        assertEquals("tok480", second.streamId)
        assertNull(second.sizeBytes)
    }

    @Test
    fun `an empty qualities list decodes as nothing verified, not an error`() {
        val response = gson.fromJson(
            """{"ok": true, "release_id": 123, "qualities": []}""".trimIndent(),
            DownloadPrepareResponse::class.java,
        )

        assertTrue(response.ok)
        assertEquals(123, response.releaseId)
        assertTrue(response.qualities.isEmpty())
    }

    @Test
    fun `a missing qualities key decodes to an empty list`() {
        val response = gson.fromJson(
            """{"ok": true, "release_id": 123}""".trimIndent(),
            DownloadPrepareResponse::class.java,
        )

        assertTrue(response.ok)
        assertTrue(response.qualities.isEmpty())
    }

    @Test
    fun `a failed prepare decodes with ok false`() {
        val response = gson.fromJson(
            """{"ok": false, "release_id": 123, "qualities": []}""".trimIndent(),
            DownloadPrepareResponse::class.java,
        )

        assertFalse(response.ok)
        assertTrue(response.qualities.isEmpty())
    }

    @Test
    fun `the request names the release and its id universe`() {
        // Salaar (2026-11-12): the same universe flag /api/v2/play
        // carries — a v1 detail's legacy id must not be read as a cat id.
        val legacy = gson.toJson(DownloadPrepareRequest(releaseId = 123, legacyReleaseId = true))
        assertTrue(legacy.contains("\"release_id\":123"))
        assertTrue(legacy.contains("\"legacy_release_id\":true"))
        val cat = gson.toJson(DownloadPrepareRequest(releaseId = 123, legacyReleaseId = false))
        assertTrue(cat.contains("\"legacy_release_id\":false"))
    }
}
