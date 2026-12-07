package com.raddstream.app.viewmodel

import java.io.File
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Device-proof quality failure (7 Dec 2026, Revyl build 2811): the
 * in-player options menu's "Quality: Auto" row closed without ever
 * opening a quality list on a downloaded file — tapped four times.
 * showQualitySheet returns silently when qualityRungs is empty, and the
 * rungs were empty for a local file because nothing is ever staged for
 * it (peekAutoLadder("local") is null, so armQualityChoices returned
 * before arming anything). The fix arms a single rung for the file
 * itself inside armQualityChoices, so the sheet opens with Auto
 * selected and the one rung.
 *
 * The ViewModel's injected deps have no fakes anywhere in the repo and
 * its controller binds a real service, so no JVM test can play a local
 * file and open the sheet for real (see PlayerExitTest). What a JVM test
 * CAN pin is the wiring the failure depends on: the local route exists
 * before the staged-ladder return, the local armer builds one rung for
 * streamId "local" and publishes it, and the empty-rungs guard stays
 * for the playback that honestly has no ladder (deep link). End-to-end
 * sheet-open still needs a device run.
 */
class PlayerLocalQualityTest {

    @Test
    fun `a local rendition is armed before the staged-ladder return`() {
        val body = armQualityChoicesBody()
        val localAt = body.indexOf("handle == \"local\"")
        assertTrue("armQualityChoices must special-case a local rendition", localAt >= 0)
        val armAt = body.indexOf("armLocalQualityChoices()")
        assertTrue("a local rendition must arm its own rungs", armAt >= 0)
        assertTrue("the local route must run before the staged lookup", armAt < body.indexOf("peekAutoLadder"))
    }

    @Test
    fun `the local armer builds one rung for the file itself`() {
        val body = armLocalQualityChoicesBody()
        assertTrue("the local rung must carry streamId \"local\"", "streamId = \"local\"" in body)
        assertTrue("the local rung must be a single-rung plan", "rungs = listOf(rung)" in body)
        assertTrue("the plan must name its own band as the start", "startBand = band" in body)
        assertTrue("Auto must point at the local rung", "autoRungHandle = \"local\"" in body)
        assertTrue("the rung must reach the sheet state", "qualityRungs = plan.rungs" in body)
        assertTrue("Auto must own the choice for a single rung", "qualityAuto = true" in body)
    }

    @Test
    fun `the sheet still refuses to open when no rung was armed`() {
        // Deep-link playback honestly has no ladder to offer — the guard
        // must stay, or the sheet would open empty there instead. The
        // local fix works by arming a rung, not by removing the guard.
        val body = showQualitySheetBody()
        assertTrue(
            "showQualitySheet must still return on empty rungs",
            "qualityRungs.isEmpty()" in body,
        )
    }

    private fun armQualityChoicesBody(): String = slice("private fun armQualityChoices()")

    private fun armLocalQualityChoicesBody(): String =
        slice("private fun armLocalQualityChoices()", "private fun switchPositionMs()")

    private fun showQualitySheetBody(): String =
        slice("fun showQualitySheet()", "fun hideQualitySheet()")

    private fun slice(startMarker: String, endMarker: String? = null): String {
        val source = File(VM_PATH).readText()
        val start = source.indexOf(startMarker)
        assertTrue("$startMarker must exist in $VM_PATH", start >= 0)
        val end = endMarker?.let { source.indexOf(it, startIndex = start) } ?: source.indexOf(
            "\n    private fun ",
            startIndex = start + startMarker.length,
        )
        assertTrue("the end of $startMarker must be found", end > start)
        return source.substring(start, end)
    }

    private companion object {
        const val VM_PATH = "src/main/kotlin/com/raddstream/app/viewmodel/PlayerViewModel.kt"
    }
}
