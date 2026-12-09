package com.raddstream.app.data

import com.raddstream.app.viewmodel.RememberedPrint
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * MM UI/UX top-10 #6: the remembered server — the print that actually
 * played, per work. The store itself is DataStore (no JVM test reads it);
 * the format, parse and prune rules are pure and pinned here.
 */
class PreferredPrintStoreTest {

    private val print = RememberedPrint(releaseId = 22, streamId = "h1080", band = "1080p")

    @Test
    fun `format and parse round-trip`() {
        val stored = formatRememberedPrint(print, updatedAtMs = 1_000L)

        assertEquals(print, parseRememberedPrint(stored))
        assertEquals(1_000L, parseRememberedPrintUpdatedAt(stored))
    }

    @Test
    fun `parse rejects a blank value`() {
        assertNull(parseRememberedPrint(null))
        assertNull(parseRememberedPrint(""))
        assertNull(parseRememberedPrint("   "))
    }

    @Test
    fun `parse rejects a short value`() {
        assertNull(parseRememberedPrint("22|h1080|1080p"))
        assertNull(parseRememberedPrint("22|h1080"))
    }

    @Test
    fun `parse rejects a non-numeric release id`() {
        assertNull(parseRememberedPrint("xx|h1080|1080p|1000"))
    }

    @Test
    fun `parse rejects a blank stream id`() {
        assertNull(parseRememberedPrint("22||1080p|1000"))
    }

    @Test
    fun `parse keeps the band as stored`() {
        val parsed = parseRememberedPrint("22|h1080|720p|1000")

        assertEquals("720p", parsed?.band)
    }

    @Test
    fun `key is stable and namespaced per work`() {
        assertEquals(preferredPrintKey("work-1"), preferredPrintKey("work-1"))
        assertTrue(preferredPrintKey("work-1").startsWith("preferred_print_"))
        assertTrue(preferredPrintKey("work-1") != preferredPrintKey("work-2"))
    }

    @Test
    fun `prune keeps only the newest entries`() {
        val entries = mapOf(
            "preferred_print_a" to "11|ha|480p|100",
            "preferred_print_b" to "22|hb|720p|300",
            "preferred_print_c" to "33|hc|1080p|200",
        )

        assertEquals(
            setOf("preferred_print_a"),
            preferredPrintKeysToPrune(entries, keep = 2),
        )
    }

    @Test
    fun `prune drops nothing at or under the cap`() {
        val entries = mapOf("preferred_print_a" to "11|ha|480p|100")

        assertTrue(preferredPrintKeysToPrune(entries, keep = 100).isEmpty())
    }

    @Test
    fun `prune treats an unreadable write time as oldest`() {
        val entries = mapOf(
            "preferred_print_a" to "11|ha|480p|xxx",
            "preferred_print_b" to "22|hb|720p|300",
        )

        assertEquals(
            setOf("preferred_print_a"),
            preferredPrintKeysToPrune(entries, keep = 1),
        )
    }
}
